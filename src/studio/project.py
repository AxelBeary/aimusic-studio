"""Project files: the small sidecar that makes a folder of MIDI files behave
like a project.

A DAW keeps "the project" outside the media: version history, mix settings,
which tracks are muted. We cannot change the source .mid, so we keep that state
next to it as JSON under <data>/projects/:

    <data>/projects/<source>.json
    <data>/projects/lineage.json     # saved-copy id -> root source id

Nothing here is authoritative for the music itself; delete the directory and
you lose history/mix settings, not a single note.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

VERSION_CAP = 60


def _safe(name: str) -> str:
    return re.sub(r'[^\w.-]', '_', str(name))[:120] or 'x'


def _dir(data_dir) -> Path:
    d = Path(data_dir) / 'projects'
    d.mkdir(parents=True, exist_ok=True)
    return d


def _path(data_dir, source_id: str) -> Path:
    return _dir(data_dir) / (_safe(source_id) + '.json')


def _write(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + '\n',
                   encoding='utf-8')
    os.replace(tmp, path)


def load(data_dir, source_id: str) -> dict:
    path = _path(data_dir, source_id)
    try:
        doc = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        doc = {}
    if not isinstance(doc, dict):
        doc = {}
    doc.setdefault('source', source_id)
    doc.setdefault('versions', [])
    doc.setdefault('settings', {})
    return doc


def record_save(data_dir, source_id: str, source_path: str, piece_id: str,
                counts: dict) -> dict:
    """Append one saved version and remember which root it came from."""
    root = source_of(data_dir, source_id)
    doc = load(data_dir, root)
    doc['source'] = root
    doc['source_path'] = str(source_path)
    if not any(v.get('piece_id') == piece_id for v in doc['versions']):
        doc['versions'].append({
            'at': round(time.time(), 3),
            'piece_id': piece_id,
            'counts': counts,
        })
        doc['versions'] = doc['versions'][-VERSION_CAP:]
    history_path = _path(data_dir, root)
    links_path = _lineage_path(data_dir)
    old_history = history_path.read_bytes() if history_path.exists() else None
    old_links = links_path.read_bytes() if links_path.exists() else None
    try:
        _write(history_path, doc)
        link(data_dir, piece_id, root)
    except Exception:
        if old_history is None:
            history_path.unlink(missing_ok=True)
        else:
            history_path.write_bytes(old_history)
        if old_links is None:
            links_path.unlink(missing_ok=True)
        else:
            links_path.write_bytes(old_links)
        raise
    return doc


def rollback_save(data_dir, source_id: str, piece_id: str) -> None:
    """Remove an unpublished partial save created by a failed approval."""
    doc = load(data_dir, source_id)
    remaining = [v for v in doc['versions'] if v.get('piece_id') != piece_id]
    if len(remaining) != len(doc['versions']):
        doc['versions'] = remaining
        _write(_path(data_dir, source_id), doc)
    links = _lineage(data_dir)
    if str(piece_id) in links:
        del links[str(piece_id)]
        _write(_lineage_path(data_dir), links)


def save_settings(data_dir, source_id: str, settings: dict) -> dict:
    doc = load(data_dir, source_id)
    doc['settings'] = dict(settings or {})
    doc['settings_at'] = round(time.time(), 3)
    _write(_path(data_dir, source_id), doc)
    return doc


# ---- lineage: a saved copy remembers the piece it was edited from ----
def _lineage_path(data_dir) -> Path:
    return _dir(data_dir) / '.lineage' / 'links.json'


def _lineage(data_dir) -> dict:
    path = _lineage_path(data_dir)
    if not path.exists():
        # Read pre-v0.6 maps once; new links live in a dedicated directory so
        # no source/project name can collide with the index.
        path = _dir(data_dir) / 'lineage-map.json'
    if not path.exists():
        path = _dir(data_dir) / 'lineage.json'
    try:
        doc = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(doc, dict):
            return {}
        return {str(k): str(v) for k, v in doc.items()
                if isinstance(v, str) and '/' in str(k)
                and str(k).split('/', 1)[0] in ('edits', 'imports')}
    except (OSError, ValueError):
        return {}


def link(data_dir, piece_id: str, source_id: str) -> None:
    if piece_id == source_id:
        return
    doc = _lineage(data_dir)
    doc[str(piece_id)] = str(source_id)
    _write(_lineage_path(data_dir), doc)


def source_of(data_dir, piece_id: str) -> str:
    """Follow the lineage chain back to the first piece (cycle-safe)."""
    doc = _lineage(data_dir)
    seen, cur = set(), str(piece_id)
    while cur in doc and cur not in seen:
        seen.add(cur)
        cur = str(doc[cur])
    return cur


def history(data_dir, piece_id: str, limit: int = 30) -> dict:
    source = source_of(data_dir, piece_id)
    doc = load(data_dir, source)
    return {'source': source, 'versions': doc['versions'][-limit:],
            'settings': doc['settings']}
