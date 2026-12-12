"""Tests for project sidecar state (version history, mix settings, lineage)."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from studio import project  # noqa: E402


def test_record_save_appends_and_links(tmp_path):
    project.record_save(tmp_path, 'song', '/x/song.mid', 'edits/song-a', {'added': 1})
    project.record_save(tmp_path, 'song', '/x/song.mid', 'edits/song-b', {'updated': 3})
    hist = project.history(tmp_path, 'song')
    assert [v['piece_id'] for v in hist['versions']] == ['edits/song-a', 'edits/song-b']
    assert hist['versions'][1]['counts'] == {'updated': 3}


def test_lineage_resolves_back_to_root(tmp_path):
    project.record_save(tmp_path, 'song', '/x/song.mid', 'edits/song-a', {})
    project.record_save(tmp_path, 'edits/song-a', '/x/song-a.mid', 'edits/song-b', {})
    assert project.source_of(tmp_path, 'edits/song-b') == 'song'
    hist = project.history(tmp_path, 'edits/song-b')
    assert hist['source'] == 'song'
    assert len(hist['versions']) == 2


def test_settings_roundtrip(tmp_path):
    project.save_settings(tmp_path, 'song', {'mute': [1, 2], 'gain': 0.8})
    hist = project.history(tmp_path, 'song')
    assert hist['settings'] == {'mute': [1, 2], 'gain': 0.8}


def test_missing_or_broken_file_returns_default(tmp_path):
    doc = project.load(tmp_path, 'nope')
    assert doc['versions'] == [] and doc['settings'] == {}
    (tmp_path / 'projects').mkdir(parents=True, exist_ok=True)
    (tmp_path / 'projects' / 'bad.json').write_text('{not json', encoding='utf-8')
    assert project.load(tmp_path, 'bad')['versions'] == []


def test_version_cap(tmp_path):
    for i in range(project.VERSION_CAP + 5):
        project.record_save(tmp_path, 'song', '/x/song.mid', f'edits/v{i}', {})
    doc = project.load(tmp_path, 'song')
    assert len(doc['versions']) == project.VERSION_CAP
    assert doc['versions'][-1]['piece_id'] == f'edits/v{project.VERSION_CAP + 4}'


@pytest.mark.parametrize('name', ['lineage', 'lineage-map'])
def test_source_named_lineage_does_not_collide_with_link_map(tmp_path, name):
    folder = tmp_path / 'projects'
    folder.mkdir()
    (folder / f'{name}.json').write_text(json.dumps({'edits/song-v1': 'song'}), encoding='utf-8')
    project.record_save(tmp_path, name, f'/music/{name}.mid', 'edits/lineage-v1', {})
    assert project.history(tmp_path, 'edits/lineage-v1')['source'] == name
    assert len(project.history(tmp_path, name)['versions']) == 1
    assert project.source_of(tmp_path, 'edits/song-v1') == 'song'
    assert (folder / '.lineage' / 'links.json').is_file()
    assert (folder / f'{name}.json').is_file()



def test_rekey_bindings_applies_deleted_then_map(tmp_path):
    bindings = {'a': {'gain': 1}, 'b': {'gain': 2}, 'c': {'gain': 3}}
    moved, orphans = project.rekey_bindings(
        bindings, {'a': 'b', 'b': 'c'}, ['b'])
    # b was deleted first, then a moved into its id; c has no mapping
    assert moved == {'b': {'gain': 1}}
    assert orphans == {'c': {'gain': 3}}


def test_record_save_writes_bindings_with_the_version(tmp_path):
    project.record_save(tmp_path, 'song', '/x/song.mid', 'edits/song-a', {},
                        bindings={'n1': {'gain': 2}},
                        orphans={'n2': {'gain': 1}})
    doc = project.load(tmp_path, 'edits/song-a')
    assert doc['sample_bindings'] == {'n1': {'gain': 2}}
    assert doc['orphan_bindings'] == {'n2': {'gain': 1}}
    assert project.load_bindings(tmp_path, 'edits/song-a') == {'n1': {'gain': 2}}


def test_record_save_removes_bindings_doc_when_publish_fails(tmp_path, monkeypatch):
    target = project._path(tmp_path, 'edits/song-a')

    def fail_link(*args, **kwargs):
        raise OSError('simulated unavailable lineage index')

    monkeypatch.setattr(project, 'link', fail_link)
    with pytest.raises(OSError, match='simulated'):
        project.record_save(tmp_path, 'song', '/x/song.mid', 'edits/song-a', {},
                            bindings={'n1': {'gain': 2}})
    assert not target.exists()
    assert project.load(tmp_path, 'song')['versions'] == []


def test_lineage_is_cycle_safe(tmp_path):
    project.link(tmp_path, 'a', 'b')
    project.link(tmp_path, 'b', 'a')
    assert project.source_of(tmp_path, 'a') in ('a', 'b')


def test_record_save_restores_full_history_when_link_fails(tmp_path, monkeypatch):
    for i in range(project.VERSION_CAP):
        project.record_save(tmp_path, 'song', '/music/song.mid', f'edits/v{i}', {})
    before = project.load(tmp_path, 'song')['versions']
    assert len(before) == project.VERSION_CAP
    oldest = before[0]['piece_id']

    def fail_link(*args, **kwargs):
        raise OSError('simulated unavailable lineage index')

    monkeypatch.setattr(project, 'link', fail_link)
    with pytest.raises(OSError, match='simulated'):
        project.record_save(tmp_path, 'song', '/music/song.mid', 'edits/failing', {})
    after = project.load(tmp_path, 'song')['versions']
    assert len(after) == project.VERSION_CAP
    assert after == before and after[0]['piece_id'] == oldest
