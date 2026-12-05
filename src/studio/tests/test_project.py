"""Tests for project sidecar state (version history, mix settings, lineage)."""
import json
import sys
from pathlib import Path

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


def test_source_named_lineage_does_not_collide_with_link_map(tmp_path):
    project.record_save(tmp_path, 'lineage', '/music/lineage.mid', 'edits/lineage-v1', {})
    assert project.history(tmp_path, 'edits/lineage-v1')['source'] == 'lineage'
    assert len(project.history(tmp_path, 'lineage')['versions']) == 1
    assert (tmp_path / 'projects' / '.lineage' / 'links.json').is_file()
    assert (tmp_path / 'projects' / 'lineage.json').is_file()


def test_lineage_is_cycle_safe(tmp_path):
    project.link(tmp_path, 'a', 'b')
    project.link(tmp_path, 'b', 'a')
    assert project.source_of(tmp_path, 'a') in ('a', 'b')


def test_record_save_restores_full_history_when_link_fails(tmp_path, monkeypatch):
    for i in range(project.VERSION_CAP):
        project.record_save(tmp_path, 'song', '/music/song.mid', f'edits/v{i}', {})
    before = project.history(tmp_path, 'song')['versions']
    original = project.link
    monkeypatch.setattr(project, 'link', lambda *a, **k: (_ for _ in ()).throw(OSError('fail')))
    try:
        project.record_save(tmp_path, 'song', '/music/song.mid', 'edits/failing', {})
    except OSError:
        pass
    else:
        raise AssertionError('expected link failure')
    assert project.history(tmp_path, 'song')['versions'] == before
    monkeypatch.setattr(project, 'link', original)
