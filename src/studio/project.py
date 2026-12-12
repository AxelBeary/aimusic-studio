"""Project files: the small sidecar that makes a folder of MIDI files behave
like a project.

A DAW keeps "the project" outside the media: version history, mix settings,
which tracks are muted. We cannot change the source .mid, so we keep that state
next to it as JSON under <data>/projects/:

    <data>/projects/<source>.json
    <data>/projects/.lineage/links.json  # saved-copy id -> root source id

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


def rekey_bindings(bindings, id_map, deleted_ids):
    """Migrate note-keyed sample bindings through one patch.

    Contract 20261207 §7: apply deleted_ids first, then id_map.  Bindings whose
    note is gone disappear; bindings we cannot place are kept in *orphans* so
    a caller can surface them instead of losing them silently.
    """
    mapped = {str(k): str(v) for k, v in (id_map or {}).items()}
    deleted = {str(x) for x in (deleted_ids or [])}
    moved, orphans = {}, {}
    for old_id, spec in dict(bindings or {}).items():
        old_id = str(old_id)
        if old_id in deleted:
            continue
        if old_id in mapped:
            moved[mapped[old_id]] = spec
        else:
            orphans[old_id] = spec
    return moved, orphans


def load_bindings(data_dir, piece_id: str) -> dict:
    doc = load(data_dir, piece_id)
    bindings = doc.get('sample_bindings')
    return dict(bindings) if isinstance(bindings, dict) else {}


def save_bindings(data_dir, piece_id: str, bindings: dict) -> dict:
    doc = load(data_dir, piece_id)
    doc['sample_bindings'] = dict(bindings or {})
    _write(_path(data_dir, piece_id), doc)
    return doc




def load_track_bindings(data_dir, piece_id: str) -> dict:
    doc = load(data_dir, piece_id)
    bindings = doc.get('track_samples')
    return dict(bindings) if isinstance(bindings, dict) else {}


def save_track_bindings(data_dir, piece_id: str, bindings: dict) -> dict:
    doc = load(data_dir, piece_id)
    doc['track_samples'] = dict(bindings or {})
    _write(_path(data_dir, piece_id), doc)
    return doc
def record_save(data_dir, source_id: str, source_path: str, piece_id: str,
                counts: dict, *, bindings: dict | None = None,
                orphans: dict | None = None) -> dict:
    """Append one saved version and remember which root it came from.

    When *bindings* is given, the saved copy's project doc receives the
    re-keyed sample bindings in the same operation.  That doc is restored (or
    removed) if publishing then fails, so MIDI and sidecar cannot diverge.
    """
    root = source_of(data_dir, source_id)
    doc = load(data_dir, root)
    doc['source'] = root
    doc['source_path'] = str(source_path)
    target_path = _path(data_dir, piece_id)
    previous_target = target_path.read_bytes() if target_path.exists() else None
    if not any(v.get('piece_id') == piece_id for v in doc['versions']):
        doc['versions'].append({
            'at': round(time.time(), 3),
            'piece_id': piece_id,
            'counts': counts,
        })
        doc['versions'] = doc['versions'][-VERSION_CAP:]
    if bindings is not None:
        if piece_id == root:
            doc['sample_bindings'] = dict(bindings)
            if orphans:
                doc['orphan_bindings'] = dict(orphans)
        else:
            piece_doc = load(data_dir, piece_id)
            piece_doc['sample_bindings'] = dict(bindings)
            if orphans:
                piece_doc['orphan_bindings'] = dict(orphans)
            _write(target_path, piece_doc)
    # Publish lineage first: a lineage write failure must not trim existing
    # history. This also migrates legacy maps before overwriting a colliding
    # legacy filename (lineage.mid or lineage-map.mid).
    previous_links = _lineage(data_dir)
    try:
        link(data_dir, piece_id, root)
        _write(_path(data_dir, root), doc)
    except OSError:
        if piece_id != root:
            _write(_lineage_path(data_dir), previous_links)
        if bindings is not None and piece_id != root:
            if previous_target is None:
                target_path.unlink(missing_ok=True)
            else:
                target_path.write_bytes(previous_target)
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
    def read(path):
        try:
            doc = json.loads(path.read_text(encoding='utf-8'))
        except (FileNotFoundError, ValueError):
            return {}
        return doc if isinstance(doc, dict) else {}

    path = _lineage_path(data_dir)
    if path.exists():
        return read(path)
    # The legacy flat filenames could also be used by project documents.
    links = {}
    for name in ('lineage.json', 'lineage-map.json'):
        links.update({k: v for k, v in read(path.parent.parent / name).items()
                      if k.startswith(('edits/', 'imports/')) and isinstance(v, str)})
    return links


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
