"""The engine behind the CLI and the MCP server.

The HTTP server has its own App (it also holds the browser cache and the
mailbox). Command-line and agent faces do not need any of that, so they share
this small engine instead: discover pieces, read one as a document, select
notes, run a transform, write a new MIDI.

Every write still goes through edit.save_patch, so the source file is never
opened for writing, no matter which face asked.
"""
from __future__ import annotations

import time
from uuid import uuid4
from pathlib import Path

from . import library, midi, ops, project
from .config import Paths
from .edit import save_patch


def _safe(name: str) -> str:
    import re
    return re.sub(r'[^\w.-]', '_', name)[:80] or 'x'


def summarize(doc, pid, title, has_audio):
    return {'id': pid, 'title': title, 'has_audio': has_audio,
            'duration': doc['duration'], 'tpb': doc['tpb'],
            'note_count': doc['note_count'],
            'tracks': [{'index': t['index'], 'name': t['name'],
                        'instrument': t['instrument'], 'program': t['program'],
                        'channel': t['channel'], 'is_drum': t['is_drum'],
                        'notes': len(t['notes'])} for t in doc['tracks']],
            'warnings': doc['warnings'][:20]}


class Engine:
    def __init__(self, paths: Paths):
        self.paths = paths.ensure()
        self.reload()

    def reload(self) -> list[library.Piece]:
        self.pieces = library.discover(self.paths.root)
        self.by_id = {p.id: p for p in self.pieces}
        return self.pieces

    # ---- lookup ----
    def find(self, key: str) -> library.Piece:
        if key in self.by_id:
            return self.by_id[key]
        # Saved copies live under the private data directory and are excluded
        # from ordinary discovery; keep their public IDs editable after approval.
        if '/' in key:
            group, name = key.split('/', 1)
            folder = {'edits': self.paths.edits, 'imports': self.paths.imports}.get(group)
            if folder and name and Path(name).name == name:
                path = next((folder / f'{name}{ext}' for ext in ('.mid', '.midi')
                             if (folder / f'{name}{ext}').is_file()), None)
                if path is not None:
                    root_id = project.source_of(self.paths.data, key)
                    source = self.by_id.get(root_id)
                    piece = library.Piece(key, path.stem, path,
                                          source.audio if source else None, group)
                    self.by_id[key] = piece
                    self.pieces.append(piece)
                    return piece
        for p in self.pieces:
            if p.title == key or p.midi.stem == key:
                return p
        raise KeyError(f'unknown piece: {key}')

    def doc(self, piece) -> dict:
        if isinstance(piece, str):
            if piece.lower().endswith(('.mid', '.midi')) and Path(piece).exists():
                return midi.build(Path(piece))
            piece = self.find(piece)
        return midi.build(piece.midi)

    # ---- reading ----
    def select(self, piece, **filters) -> list[dict]:
        doc = self.doc(piece)
        return ops.select(doc, **filters)

    def summary(self, piece) -> dict:
        if isinstance(piece, str):
            piece = self.find(piece)
        doc = midi.build(piece.midi)
        return summarize(doc, piece.id, piece.title, piece.audio is not None)

    # ---- writing ----
    def _out(self, piece, tag: str, out: str | None, out_dir: str | None) -> Path:
        if out:
            return Path(out).expanduser()
        folder = Path(out_dir).expanduser() if out_dir else self.paths.edits
        return folder / f'{_safe(piece.title)}--{_safe(tag)}-{uuid4().hex[:12]}.mid'

    def transform(self, piece, op: str, params: dict | None = None,
                  filters: dict | None = None, *, out: str | None = None,
                  out_dir: str | None = None) -> dict:
        if isinstance(piece, str):
            piece = self.find(piece)
        doc = self.doc(piece)
        before = ops.select(doc, **(filters or {}))
        if not before:
            raise ValueError('no notes matched those filters')
        after = ops.apply(before, op, **(params or {}))
        patch = ops.diff(before, after)
        if not (patch['updates'] or patch['adds'] or patch['deletes']):
            return {'ok': True, 'changed': 0, 'selected': len(before),
                    'path': None, 'detail': 'nothing to change'}
        target = self._out(piece, op, out, out_dir)
        res = save_patch(piece.midi, patch, target)
        res.update({'op': op, 'selected': len(before),
                    'source': str(piece.midi), 'source_untouched': True})
        return res

    def add_notes(self, piece, notes: list[dict], *, out: str | None = None,
                  out_dir: str | None = None) -> dict:
        if isinstance(piece, str):
            piece = self.find(piece)
        if not notes:
            raise ValueError('no notes to add')
        target = self._out(piece, 'add', out, out_dir)
        res = save_patch(piece.midi, {'adds': notes}, target)
        res.update({'source': str(piece.midi), 'source_untouched': True})
        return res

    def delete_notes(self, piece, ids: list[str], *, out: str | None = None,
                     out_dir: str | None = None) -> dict:
        if isinstance(piece, str):
            piece = self.find(piece)
        if not ids:
            raise ValueError('no ids given')
        target = self._out(piece, 'delete', out, out_dir)
        res = save_patch(piece.midi, {'deletes': ids}, target)
        res.update({'source': str(piece.midi), 'source_untouched': True})
        return res

    def set_track(self, piece, index: int, *, out: str | None = None,
                  out_dir: str | None = None, **meta) -> dict:
        if isinstance(piece, str):
            piece = self.find(piece)
        edit = {'index': int(index)}
        for k in ('name', 'program', 'channel', 'volume', 'pan'):
            if k in meta and meta[k] is not None:
                edit[k] = meta[k]
        if len(edit) == 1:
            raise ValueError('nothing to change (pass name/program/channel/volume/pan)')
        target = self._out(piece, 'track', out, out_dir)
        res = save_patch(piece.midi, {'track_edits': [edit]}, target)
        res.update({'source': str(piece.midi), 'source_untouched': True})
        return res

    def patch(self, piece, patch: dict, *, out: str | None = None,
              out_dir: str | None = None) -> dict:
        if isinstance(piece, str):
            piece = self.find(piece)
        target = self._out(piece, 'patch', out, out_dir)
        res = save_patch(piece.midi, patch, target)
        res.update({'source': str(piece.midi), 'source_untouched': True})
        return res


    # ---- controller lanes / file-wide meta / project history ----
    def set_cc(self, piece, index: int, controller, points: list,
               *, out: str | None = None, out_dir: str | None = None) -> dict:
        if isinstance(piece, str):
            piece = self.find(piece)
        target = self._out(piece, 'cc', out, out_dir)
        res = save_patch(piece.midi, {'cc_edits': [{
            'index': int(index), 'controller': controller,
            'points': [[int(p[0]), int(p[1])] for p in points]}]}, target)
        res.update({'source': str(piece.midi), 'source_untouched': True})
        return res

    def edit_meta(self, piece, meta: dict, *, out: str | None = None,
                  out_dir: str | None = None) -> dict:
        if isinstance(piece, str):
            piece = self.find(piece)
        if not meta:
            raise ValueError('meta must contain tempo / time_signatures / markers')
        target = self._out(piece, 'meta', out, out_dir)
        res = save_patch(piece.midi, {'meta_edits': dict(meta)}, target)
        res.update({'source': str(piece.midi), 'source_untouched': True})
        return res

    def history(self, piece) -> dict:
        from . import project
        if isinstance(piece, str):
            piece = self.find(piece)
        return project.history(self.paths.data, piece.id)

    def stems(self, piece, *, mute=(), solo=None, gains=None) -> dict:
        from .render import render_stems
        if isinstance(piece, str):
            piece = self.find(piece)
        out_dir = self.paths.previews / 'stems' / piece.id.replace('/', '_')
        res = render_stems(piece.midi, out_dir, self.paths.soundfont,
                           self.paths.fluidsynth, mute=mute, solo=solo,
                           gains=gains)
        res['dir'] = str(out_dir)
        return res

    # ---- audio offset ----
    def offset(self, piece, force: bool = False) -> dict:
        from . import align
        if isinstance(piece, str):
            piece = self.find(piece)
        cached = align.load_offsets(self.paths.data).get(piece.id)
        if isinstance(cached, (int, float)) and not isinstance(cached, bool):
            cached = {'ok': True, 'offset': float(cached), 'confidence': 1.0,
                      'method': 'manual'}
        if isinstance(cached, dict) and not force:
            return {**cached, 'cached': True}
        if not piece.audio:
            return {'ok': False, 'offset': 0.0, 'detail': 'no audio for this piece'}
        res = align.estimate_offset(piece.midi, piece.audio)
        if res.get('ok'):
            all_off = align.load_offsets(self.paths.data)
            all_off[piece.id] = {**res, 'piece': piece.id, 'at': time.time()}
            align.save_offsets(self.paths.data, all_off)
        return {**res, 'cached': False}
