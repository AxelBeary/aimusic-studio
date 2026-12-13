"""Local HTTP server: static UI + JSON API + audio streaming.

Design:
  * zero web framework, stdlib only
  * review state and saved copies live under the configured data directory;
    the source MIDI is never opened for writing
  * the mailbox lives in memory (restart clears it) — simple on purpose
  * every response that could be slow is its own endpoint, so the UI never blocks
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import mimetypes
import re
import threading
import time
import urllib.parse
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import mido

from . import (
    __version__,
    align,
    annotations,
    instruments,
    library,
    midi,
    notation,
    ops,
    project,
    review_audio,
    samples,
    theory,
)
from . import peaks as peaksmod
from .collaboration import (
    MAX_FINISHED,
    MAX_MIDI_BYTES,
    MAX_PENDING,
    Proposal,
    stage,
)
from .config import Paths
from .edit import prepare_patch, write_new_midi
from .render import apply_mix, filter_tracks, render_stems, trim_wav
from .render import render as render_preview
from .review_store import ReviewStore

WEB = Path(__file__).resolve().parent / 'web'
CACHE_SCHEMA = 5          # bump when midi.py's output shape changes
MAX_UPLOAD = 32 * 1024 * 1024


def _safe(name: str) -> str:
    return re.sub(r'[^\w.-]', '_', name)[:80] or 'x'


def _stamp() -> str:
    # Distinguish multiple saves/imports in the same wall-clock second.
    return time.strftime('%Y%m%d-%H%M%S') + '-' + uuid4().hex[:12]


# The engine owns this exception: MCP, CLI and HTTP all raise it, and a
# separate class here would silently fail every isinstance() check.
# Deferred on purpose -- engine imports server-adjacent modules, so hoisting
# this to the top of the file would close the cycle.
from .engine import ConflictError, file_rev  # noqa: E402


def as_record(value) -> dict:
    """Normalise a cached offset (float from an old file, or a full record)."""
    if isinstance(value, dict):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return {'ok': True, 'offset': float(value), 'confidence': 1.0,
                'method': 'manual'}
    return {}


def visible_history(app, piece_id: str) -> dict:
    """History without versions whose saved file is no longer on disk."""
    doc = project.history(app.paths.data, piece_id)
    doc['versions'] = [v for v in doc.get('versions') or []
                       if v.get('piece_id') in app.by_id]
    return doc


def parse_gains(raw) -> dict:
    """'0:100:64,3:80:20' -> {0: (100, 64), 3: (80, 20)}."""
    out = {}
    for part in str(raw or '').split(','):
        bits = part.split(':')
        if len(bits) != 3:
            continue
        try:
            out[int(bits[0])] = (max(0, min(127, int(bits[1]))),
                                 max(0, min(127, int(bits[2]))))
        except ValueError:
            continue
    return out


# ────────────────────────── mailbox ──────────────────────────
class Room:
    def __init__(self, limit: int = 500):
        self._msgs: list[dict] = []
        self._lock = threading.Lock()
        self._seq = 0
        self._limit = limit

    def add(self, frm: str, text: str, kind: str = 'text', payload=None) -> dict:
        with self._lock:
            self._seq += 1
            m = {'seq': self._seq, 'from': frm, 'text': text, 'kind': kind,
                 'payload': payload, 'ts': time.time()}
            self._msgs.append(m)
            if len(self._msgs) > self._limit:
                del self._msgs[:100]
            return m

    def since(self, seq: int, *, only_from=None) -> tuple[int, list[dict]]:
        with self._lock:
            out = [m for m in self._msgs if m['seq'] > seq
                   and (only_from is None or m['from'] in only_from)]
            return self._seq, out

    def wait(self, seq: int, wait_s: float, *, only_from=('human',)) -> tuple[int, list[dict], bool]:
        deadline = time.time() + max(0.0, min(55.0, wait_s))
        while True:
            s, msgs = self.since(seq, only_from=only_from)
            if msgs:
                return s, msgs, False
            if time.time() >= deadline:
                return s, msgs, True
            time.sleep(0.25)


# ────────────────────────── app ──────────────────────────
class App:
    def __init__(self, paths: Paths, pieces: list[library.Piece]):
        self.paths = paths.ensure()
        self.pieces = list(pieces)
        self.by_id = {p.id: p for p in self.pieces}
        self.cache: OrderedDict[str, dict] = OrderedDict()
        self.cache_max = 24
        self.room = Room()
        # 人在窗口里改动过的音符（尚未另存），agent 可通过 /api/pending_edits 读到
        self.pending: list[dict] = []
        self.pending_seq = 0
        self._offset_lock = threading.Lock()
        # Serialize save-as → lineage/history publication.
        # ThreadingHTTPServer could otherwise race sidecar read/modify/write.
        self._save_lock = threading.Lock()
        # AIMUSIC_DATA may be shared between different music roots.
        root_key = hashlib.sha256(str(paths.root.resolve()).encode()).hexdigest()[:24]
        review_dir = paths.data / 'reviews' / root_key
        self.reviews = ReviewStore(review_dir)
        self.proposals = self.reviews.load_proposals()
        self._review_render = threading.Lock()
        self._source_hashes: dict[str, str] = {}
        self._cache_revs: dict[str, str] = {}
        self._offsets = align.load_offsets(self.paths.data)
        self.annotations = annotations.AnnotationStore(data_dir=review_dir)
        self.rev = 0                    # bumped on every write / registration
        self.scan_session()

    # ---- session files (saved edits / imports) ----
    def scan_session(self):
        """Make every already-saved edit/import openable after a restart."""
        for folder, group in ((self.paths.edits, 'edits'), (self.paths.imports, 'imports')):
            if not folder.exists():
                continue
            for f in sorted(f for f in folder.iterdir()
                            if f.is_file() and f.suffix.lower() in library.MIDI_EXT):
                pid = f'{group}/{f.stem}'
                root = project.source_of(self.paths.data, pid)
                src = self.by_id.get(root)
                self.register(f, group=group, quiet=True,
                              audio=src.audio if src else None)

    def register(self, path: Path, group: str = 'session',
                 title: str | None = None, quiet: bool = False,
                 audio: Path | None = None) -> library.Piece:
        path = Path(path).resolve()
        pid = f'{group}/{path.stem}'
        if pid in self.by_id:
            return self.by_id[pid]
        if audio is None:
            local = path.with_suffix('.wav')
            audio = local if local.exists() else None
        p = library.Piece(id=pid, title=title or path.stem, midi=path,
                          audio=audio, group=group)
        self.pieces.append(p)
        self.by_id[p.id] = p
        if not quiet:
            self.cache.pop(pid, None)
        self.rev += 1
        return p

    # ---- document cache ----
    def _cache_file(self, pid: str) -> Path:
        return self.paths.cache / f'{_safe(pid)}.v{CACHE_SCHEMA}.json'

    # Lock order: _save_lock only, never acquired twice.  load() and
    # save_settings() both take it, so a reader can never cache a value that a
    # concurrent save already superseded (rev-studio-ui R1).  Known residual:
    # apply_patch holds the lock across MIDI IO, so a very large project can
    # delay a concurrent GET /api/piece (measured small MIDI only).
    # Review trail: docs/governance/reviews/STUDIO-RESIDUALS__rev-studio__复核报告-r2.md
    def load(self, pid: str) -> dict:
        p = self.by_id.get(pid)
        if not p:
            raise KeyError(pid)
        source = p.midi.read_bytes()
        source_hash = hashlib.sha256(source).hexdigest()
        source_rev = file_rev(p.midi)
        cached_doc = self.cache.get(pid)
        if (cached_doc and self._source_hashes.get(pid) == source_hash
                and self._cache_revs.get(pid) == source_rev):
            self.cache.move_to_end(pid)
            return cached_doc
        # Parse the exact bytes whose digest is returned to note-reading clients;
        # do not combine an older JSON cache with a newer file revision.
        doc = midi.document(mido.MidiFile(file=io.BytesIO(source)))
        cached = as_record(self.get_offset(pid, compute=False))
        # Only an offset a human approved (or that was confident enough) may
        # move the playhead; a low-confidence guess stays advisory.
        trusted = bool(cached.get('ok')) and (
            float(cached.get('confidence') or 0) >= 0.25
            or str(cached.get('method')) in ('manual', 'auto'))
        # 读 settings 与发布缓存必须和 save_settings 互斥：否则保存刚好在
        # 「读完 history」与「写入 cache」之间落地，旧 settings 会覆盖掉刚刷新的
        # 缓存，客户端读回旧值（复核席 rev-studio-ui 残留 B：TOCTOU）。
        with self._save_lock:
            hist = project.history(self.paths.data, pid)
            doc.update({'id': pid, 'title': p.title, 'group': p.group,
                        'has_audio': p.audio is not None,
                        'wav': f'/audio/{urllib.parse.quote(pid)}' if p.audio else None,
                        'offset': float(cached.get('offset') or 0.0) if trusted else 0.0,
                        'rev': source_rev, 'proposal_rev': source_hash,
                        'settings': hist.get('settings') or {},
                        'sample_bindings': samples.with_urls(self.paths.data, pid),
                        'track_samples': samples.track_with_urls(self.paths.data, pid)})
            self.cache[pid] = doc
            self._source_hashes[pid] = source_hash
            self._cache_revs[pid] = source_rev
            if len(self.cache) > self.cache_max:
                evicted, _ = self.cache.popitem(last=False)
                self._source_hashes.pop(evicted, None)
                self._cache_revs.pop(evicted, None)
        return doc

    def save_settings(self, pid: str, settings: dict) -> dict:
        """Save a piece's project settings and refresh the cached document.

        load() caches the parsed MIDI together with the settings sidecar, so
        without this refresh a client that just saved would read the previous
        values back from the cache.
        """
        # 自带锁：load() 也在同一把锁内读 history + 发布缓存，保证「保存 →
        # 刷新缓存」与「读盘 → 发布缓存」不会交错（TOCTOU）。
        with self._save_lock:
            root = project.source_of(self.paths.data, pid)
            doc = project.save_settings(self.paths.data, root, settings)
            saved = doc.get('settings') or {}
            # settings 是「按源文件」存的，不是按 piece id：同一 root 下的多份另存
            # （edits/x、edits/y …）共用同一份 settings。只刷新被保存的那一个 id 会让
            # 其余同源缓存留着旧值（复核席 rev-studio-ui 的残留 A：预热后存 x、读 y 仍得旧值）。
            for key in list(self.cache):
                try:
                    same_source = project.source_of(self.paths.data, key) == root
                except Exception:
                    same_source = False
                if same_source or key == str(pid) or key == root:
                    self.cache[key]['settings'] = saved
        return {'root': root, 'settings': saved}


    def sample_bindings(self, pid):
        if pid not in self.by_id:
            raise KeyError(pid)
        return samples.with_urls(self.paths.data, pid)

    def save_binding(self, pid, body):
        p = self.by_id.get(pid)
        if not p:
            raise KeyError(pid)
        note_id = str(body.get('note_id') or body.get('note') or '')
        if not note_id:
            raise ValueError('note_id is required')
        ids = {n[4] for t in midi.build(p.midi)['tracks'] for n in t['notes']}
        if note_id not in ids:
            raise ValueError('note id is not in this piece')
        spec = samples.normalize_binding(self.paths.root, body)
        with self._save_lock:
            bindings = project.load_bindings(self.paths.data, pid)
            bindings[note_id] = spec
            project.save_bindings(self.paths.data, pid, bindings)
            self.invalidate(pid)
        return samples.with_urls(self.paths.data, pid).get(note_id)

    def remove_binding(self, pid, note_id):
        if pid not in self.by_id:
            raise KeyError(pid)
        with self._save_lock:
            bindings = project.load_bindings(self.paths.data, pid)
            if str(note_id or '') not in bindings:
                return {'ok': True, 'removed': False}
            bindings.pop(str(note_id or ''))
            project.save_bindings(self.paths.data, pid, bindings)
            self.invalidate(pid)
        return {'ok': True, 'removed': True}


    def track_bindings(self, pid):
        if pid not in self.by_id:
            raise KeyError(pid)
        return samples.track_with_urls(self.paths.data, pid)

    def save_track_binding(self, pid, body):
        p = self.by_id.get(pid)
        if not p:
            raise KeyError(pid)
        track = body.get('track')
        if type(track) is not int:
            raise ValueError('track must be an integer')
        ids = {t['index'] for t in midi.build(p.midi)['tracks']}
        if track not in ids:
            raise ValueError('track index is not in this piece')
        spec = samples.normalize_track_binding(self.paths.root, body)
        key = str(track)
        with self._save_lock:
            bindings = project.load_track_bindings(self.paths.data, pid)
            bindings[key] = spec
            project.save_track_bindings(self.paths.data, pid, bindings)
            self.invalidate(pid)
        return samples.track_with_urls(self.paths.data, pid).get(key)

    def remove_track_binding(self, pid, track):
        if pid not in self.by_id:
            raise KeyError(pid)
        if type(track) is not int:
            raise ValueError('track must be an integer')
        key = str(track)
        with self._save_lock:
            bindings = project.load_track_bindings(self.paths.data, pid)
            if key not in bindings:
                return {'ok': True, 'removed': False}
            bindings.pop(key)
            project.save_track_bindings(self.paths.data, pid, bindings)
            self.invalidate(pid)
        return {'ok': True, 'removed': True}

    def track_sample_file(self, pid, track):
        spec, source = samples.resolve_track(self.paths.data, pid, track)
        if not spec or not source:
            return None
        path, _rel = samples.normalize_source(self.paths.root, source)
        return path
    def sample_file(self, pid, note_id):
        spec, source = samples.resolve(self.paths.data, pid, note_id)
        if not spec or not source:
            return None
        path, _rel = samples.normalize_source(self.paths.root, source)
        return path

    def invalidate(self, pid: str):
        self.cache.pop(pid, None)
        self._source_hashes.pop(pid, None)
        self._cache_revs.pop(pid, None)
        f = self._cache_file(pid)
        try:
            f.unlink(missing_ok=True)
        except OSError:
            pass

    # ---- audio/MIDI alignment (P1) ----
    def get_offset(self, pid: str, *, compute: bool = True, force: bool = False) -> dict:
        p = self.by_id.get(pid)
        if not p:
            return {'ok': False, 'offset': 0.0, 'detail': 'unknown piece'}
        cached = as_record(self._offsets.get(pid))
        if cached and not force:
            return {**cached, 'cached': True}
        if not compute:
            return {'ok': False, 'offset': 0.0, 'cached': False}
        if not p.audio:
            return {'ok': False, 'offset': 0.0, 'detail': 'no audio for this piece'}
        with self._offset_lock:
            res = align.estimate_offset(p.midi, p.audio)
            if res.get('ok') and float(res.get('confidence') or 0) >= 0.25:
                res.update({'piece': pid, 'audio': p.audio.name,
                            'at': time.time()})
                self._offsets[pid] = res
                align.save_offsets(self.paths.data, self._offsets)
            res['cached'] = False
            return res

    def set_offset(self, pid: str, offset: float, *, source: str = 'manual') -> dict:
        res = {'ok': True, 'offset': round(float(offset), 4), 'confidence': 1.0,
               'method': source, 'detail': 'set by hand', 'piece': pid,
               'at': time.time()}
        self._offsets[pid] = res
        align.save_offsets(self.paths.data, self._offsets)
        if pid in self.cache:
            self.cache[pid]['offset'] = res['offset']
        return res

    # ---- saving ----
    def apply_patch(self, pid: str, patch: dict, *, out_dir: str | None = None,
                    out_name: str | None = None, base: str | None = None) -> dict:
        p = self.by_id.get(pid)
        if not p:
            raise KeyError(pid)
        with self._save_lock:
            return self._apply_patch_locked(pid, p, patch, out_dir=out_dir,
                                            out_name=out_name, base=base)

    def _apply_patch_locked(self, pid: str, p: library.Piece, patch: dict, *,
                            out_dir: str | None, out_name: str | None,
                            base: str | None) -> dict:
        rev = file_rev(p.midi)
        source = p.midi.read_bytes()
        if base and (file_rev(p.midi) != rev
                     or base not in (rev, hashlib.sha256(source).hexdigest())):
            raise ConflictError(f'{p.id} changed on disk since it was loaded')
        target_dir = self.paths.edits
        if out_dir:
            cand = (Path(out_dir) if Path(out_dir).is_absolute()
                    else self.paths.root / out_dir).resolve()
            root = self.paths.root.resolve()
            if cand != root and not cand.is_relative_to(root):
                raise ValueError('out_dir must be inside the music root')
            target_dir = cand
        root = project.source_of(self.paths.data, p.id)
        root_piece = self.by_id.get(root)
        base_title = root_piece.title if root_piece else p.title
        name = _safe(out_name or f'{base_title}--edited-{_stamp()}') + '.mid'
        target = target_dir / name
        if f'edits/{target.stem}' in self.by_id:
            raise ConflictError('a saved version already has that name')
        raw, counts, id_changes = prepare_patch(source, patch)
        moved = orphans = None
        bindings = project.load_bindings(self.paths.data, p.id)
        if bindings:
            moved, orphans = project.rekey_bindings(
                bindings, id_changes['id_map'], id_changes['deleted_ids'])
        if not moved and not orphans:
            moved = orphans = None
        res = write_new_midi(target, raw, counts)
        res.update(id_changes)
        try:
            result = self._publish_version(p, root, target, res,
                                           bindings=moved, orphans=orphans)
        except OSError:
            project.rollback_save(self.paths.data, root, f'edits/{target.stem}')
            target.unlink(missing_ok=True)
            raise
        self.pending = []
        return result

    def _publish_version(self, p, root, target, res, *, bindings=None, orphans=None):
        pid = f'edits/{target.stem}'
        project.record_save(self.paths.data, root, str(p.midi), pid, {
            'updated': res.get('updated', 0), 'added': res.get('added', 0),
            'deleted': res.get('deleted', 0),
            'cc_tracks': res.get('cc_tracks', 0),
            'meta_events': res.get('meta_events', 0),
        }, bindings=bindings, orphans=orphans)
        if orphans:
            res['orphan_bindings'] = dict(orphans)
        newp = self.register(target, group='edits', audio=p.audio)
        res.update({'piece_id': newp.id, 'title': newp.title,
                    'source': str(p.midi), 'source_untouched': True,
                    'source_rev': file_rev(p.midi), 'root_piece': root})
        return res

    @staticmethod
    def _proposal_source(path, base):
        try:
            with path.open('rb') as f:
                source = f.read(MAX_MIDI_BYTES + 1)
        except FileNotFoundError as e:
            raise ConflictError('source MIDI is no longer available') from e
        if len(source) > MAX_MIDI_BYTES:
            raise ValueError('source MIDI is too large for proposal preview')
        if not isinstance(base, str) or hashlib.sha256(source).hexdigest() != base:
            raise ConflictError('source MIDI changed; read it again before proposing')
        return source

    def propose(self, pid, base, summary, patch):
        if not isinstance(base, str) or not base:
            raise ValueError('base revision is required')
        if not isinstance(summary, str) or not 1 <= len(summary.strip()) <= 500:
            raise ValueError('summary must be 1–500 characters')
        with self._save_lock:
            if sum(p.info['status'] == 'pending' for p in self.proposals.values()) >= MAX_PENDING:
                raise ConflictError('proposal queue is full; review a pending proposal first')
            p = self.by_id[pid]
            source = self._proposal_source(p.midi, base)
            raw, counts, preview, id_changes = stage(source, patch)
            uid = uuid4().hex
            info = {'id': uid, 'piece': pid, 'title': p.title, 'base': base,
                    'summary': summary.strip(), 'status': 'pending',
                    'counts': counts, 'preview': preview,
                    'listen_start': review_audio.suggest_start(source, raw)}
            self._save_proposal(uid, Proposal(info, base, raw, id_changes))
            return info.copy()

    def _save_proposal(self, uid, proposal):
        # Called under _save_lock. Publish to readers only after the durable write.
        updated = {**self.proposals, uid: proposal}
        finished = [k for k, v in updated.items()
                    if k != uid and v.info['status'] != 'pending']
        limit = MAX_FINISHED - int(proposal.info['status'] != 'pending')
        for key in finished[:max(0, len(finished) - limit)]:
            del updated[key]
        self.reviews.save_proposals(updated)
        self.proposals = updated

    def _review_inputs(self, uid):
        with self._save_lock:
            proposal = self.proposals[uid]
            if proposal.info['status'] != 'pending':
                raise ConflictError('this proposal has already been decided')
            piece = self.by_id[proposal.info['piece']]
            return self._proposal_source(piece.midi, proposal.source_hash), proposal.raw

    def sketch(self, uid, side):
        """Recheck the source on every sketch request, even without a renderer."""
        source, _ = self._review_inputs(uid)
        with self._save_lock:
            info = self.proposals[uid].info
            if info['status'] != 'pending':
                raise ConflictError('this proposal has already been decided')
        if side in ('before', 'after'):
            return info['preview'][side]
        if side != 'melody':
            raise ValueError('unknown sketch type')
        return review_audio.melody_excerpt(source, info.get('listen_start', 0))

    def compare_audio(self, uid, start, seconds):
        for value in (start, seconds):
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError('time values must be finite numbers')
        if start < 0 or not 2 <= seconds <= 30:
            raise ValueError('start must be nonnegative and length must be 2–30 seconds')
        if not self._review_render.acquire(blocking=False):
            raise ConflictError('正在准备另一段试听，请稍后重试')
        try:
            source, candidate = self._review_inputs(uid)
            a, b = review_audio.render_pair(source, candidate, self.paths.fluidsynth,
                                            self.paths.soundfont, start=start, seconds=seconds)
            # Rendering can take seconds. A decision or external edit invalidates the pair.
            self._review_inputs(uid)
            return {'before': base64.b64encode(a).decode('ascii'),
                    'after': base64.b64encode(b).decode('ascii'),
                    'soundfont': self.paths.soundfont.name}
        finally:
            self._review_render.release()

    def proposal_list(self, uid=None):
        with self._save_lock:
            if uid is not None:
                return {'proposal': self.proposals[uid].info.copy()}
            return {'proposals': [{k: v for k, v in p.info.items() if k != 'preview'}
                                  for p in reversed(list(self.proposals.values()))]}

    def decide(self, uid, decision):
        if decision not in ('accept', 'reject'):
            raise ValueError('decision must be accept or reject')
        status = 'accepted' if decision == 'accept' else 'rejected'
        with self._save_lock:
            proposal = self.proposals[uid]
            info = proposal.info.copy()
            if info['status'] == status:
                return info.copy()
            if info['status'] != 'pending':
                raise ConflictError('this proposal has already been decided')
            p = self.by_id.get(info['piece'])
            if p is None and decision == 'accept':
                raise ConflictError('source MIDI is no longer available')
            # Use the proposed title even if the library has been reindexed.
            target = self.paths.edits / f"{_safe(info['title'])[:40]}--ai-{uid}.mid"
            piece_id = f'edits/{target.stem}'
            if decision == 'accept':
                source = self._proposal_source(p.midi, info['base'])
                if hashlib.sha256(source).hexdigest() != proposal.source_hash:
                    raise ConflictError('source MIDI changed since the preview; ask for a new proposal')
                root = project.source_of(self.paths.data, p.id)
                moved = orphans = None
                bindings = project.load_bindings(self.paths.data, p.id)
                if bindings:
                    moved, orphans = project.rekey_bindings(
                        bindings, proposal.id_changes['id_map'],
                        proposal.id_changes['deleted_ids'])
                if not moved and not orphans:
                    moved = orphans = None
                if target.exists():
                    if target.read_bytes() != proposal.raw:
                        raise ConflictError('an unexpected file already occupies this proposal version')
                    res = {'ok': True, 'path': str(target), 'bytes': len(proposal.raw),
                           **info['counts']}
                else:
                    res = write_new_midi(target, proposal.raw, info['counts'])
                try:
                    res = self._publish_version(p, root, target, res,
                                               bindings=moved, orphans=orphans)
                except OSError:
                    # Keep the file until sidecars are rolled back so a retry
                    # can finish cleanup if the metadata filesystem is failing.
                    project.rollback_save(self.paths.data, root, piece_id)
                    target.unlink(missing_ok=True)
                    raise
                info['piece_id'] = res['piece_id']
                if res.get('orphan_bindings'):
                    info['orphan_bindings'] = res['orphan_bindings']
            elif target.exists():
                if p is None:
                    raise ConflictError('restore the source before resolving a partial save')
                if target.read_bytes() != proposal.raw:
                    raise ConflictError('cannot reject: unexpected data exists at this proposal path')
                root = project.source_of(self.paths.data, p.id)
                project.rollback_save(self.paths.data, root, piece_id)
                target.unlink()
            info['status'] = status
            try:
                self._save_proposal(uid, Proposal(info, proposal.source_hash, b'', proposal.id_changes))
            except (OSError, ValueError):
                if decision == 'accept':
                    project.rollback_save(self.paths.data, root, piece_id)
                    target.unlink(missing_ok=True)
                    self.by_id.pop(piece_id, None)
                    self.pieces[:] = [item for item in self.pieces if item.id != piece_id]
                    self.cache.pop(piece_id, None)
                raise
            return info.copy()


def make_handler(app: App):
    class H(BaseHTTPRequestHandler):
        server_version = f'aimusic-studio/{__version__}'

        def log_message(self, fmt, *args):
            s = self.path
            if '/api/' in s or s.startswith('/web/') or s.endswith(('.css', '.js')):
                return
            super().log_message(fmt, *args)

        # ---- helpers ----
        def _json(self, obj, code=200):
            body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def _file(self, path: Path, download: str | None = None):
            if not path or not path.exists() or not path.is_file():
                return self._json({'error': 'not found'}, 404)
            ctype = mimetypes.guess_type(str(path))[0] or 'application/octet-stream'
            size = path.stat().st_size
            start, end, status = 0, size - 1, 200
            rng = self.headers.get('Range')
            if rng and rng.startswith('bytes='):
                a, _, b = rng[6:].split(',')[0].strip().partition('-')
                start = int(a) if a else 0
                end = min(int(b) if b else size - 1, size - 1)
                status = 206
            length = max(0, end - start + 1)
            self.send_response(status)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(length))
            self.send_header('Accept-Ranges', 'bytes')
            if status == 206:
                self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
            if download:
                self.send_header('Content-Disposition',
                                 f'attachment; filename="{urllib.parse.quote(download)}"')
            self.end_headers()
            with path.open('rb') as f:
                f.seek(start)
                left = length
                while left > 0:
                    chunk = f.read(min(65536, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)

        def _body(self) -> bytes:
            n = int(self.headers.get('Content-Length') or 0)
            if n > MAX_UPLOAD:
                raise ValueError('body too large')
            return self.rfile.read(n) if n else b''

        def _qs(self, name, default=None):
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            vals = qs.get(name)
            return vals[0] if vals else default

        # ---- annotations (human marks a span, agent reads the context) ----
        @staticmethod
        def _wants_annotation_context(ann):
            return (bool(ann.get('note_ids')) or ann.get('start_tick') is not None
                    or ann.get('end_tick') is not None or ann.get('track') is not None)

        def _annotation_context(self, pid, ann):
            if not self._wants_annotation_context(ann):
                return None
            return annotations.build_context(
                app.load(pid), ann.get('note_ids') or [],
                ann.get('start_tick'), ann.get('end_tick'), ann.get('track'))

        def _annotation_save(self, data):
            pid = data.get('piece')
            if not isinstance(pid, str) or not pid:
                return self._json({'error': 'missing piece'}, 400)
            if pid not in app.by_id:
                return self._json({'error': 'unknown piece', 'id': pid}, 404)
            aid = data.get('id')
            if aid is not None and (not isinstance(aid, str) or not aid):
                return self._json({'error': 'bad annotation id'}, 400)
            fields = {name: data[name] for name in
                      ('comment', 'note_ids', 'start_tick', 'end_tick', 'track',
                       'time_space') if name in data}
            try:
                if aid:
                    current = app.annotations.get(aid)
                    if current['piece_id'] != pid:
                        return self._json({'error': 'unknown annotation', 'id': aid}, 404)
                    if set(fields) & {'note_ids', 'start_tick', 'end_tick', 'track', 'time_space'}:
                        fields['context_factory'] = lambda ann: self._annotation_context(pid, ann)
                    ann = app.annotations.update(aid, **fields)
                    return self._json({'ok': True, 'annotation': ann})
                if 'comment' not in data:
                    return self._json({'error': 'missing comment'}, 400)
                ann = app.annotations.create(
                    pid, actor=str(data.get('actor') or 'human'),
                    context_factory=lambda ann: self._annotation_context(pid, ann), **fields)
                return self._json({'ok': True, 'annotation': ann}, 201)
            except KeyError:
                return self._json({'error': 'unknown annotation', 'id': aid}, 404)
            except ValueError as exc:
                return self._json({'error': 'annotation rejected',
                                   'detail': str(exc)}, 400)

        def _annotation_decision(self, data):
            aid = data.get('id')
            if not isinstance(aid, str) or not aid:
                return self._json({'error': 'missing id'}, 400)
            action = data.get('action')
            if action not in ('complete', 'dismiss'):
                return self._json(
                    {'error': 'action must be complete or dismiss'}, 400)
            try:
                ann = app.annotations.decide(
                    aid, action=action,
                    request_version=data.get('request_version'),
                    note=data.get('note'),
                    actor=str(data.get('actor') or 'agent'))
            except KeyError:
                return self._json({'error': 'unknown annotation', 'id': aid}, 404)
            except annotations.ConflictError as exc:
                current = None
                try:
                    current = app.annotations.get(aid)['request_version']
                except KeyError:
                    pass
                return self._json({'error': 'conflict', 'detail': str(exc),
                                   'current_version': current}, 409)
            except ValueError as exc:
                return self._json({'error': 'annotation rejected',
                                   'detail': str(exc)}, 400)
            return self._json({'ok': True, 'annotation': ann})

        # ---- GET ----
        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            path = urllib.parse.unquote(u.path)

            if path == '/favicon.ico':
                self.send_response(204)
                self.end_headers()
                return
            if path in ('/', '/index.html'):
                return self._file(WEB / 'index.html')
            if path.startswith('/web/'):
                return self._file(WEB / path[5:])

            if path == '/api/proposals':
                try:
                    return self._json({'ok': True, **app.proposal_list(self._qs('id'))})
                except KeyError:
                    return self._json({'error': 'unknown proposal'}, 404)

            if path == '/api/annotations':
                pid = self._qs('piece')
                if pid is not None and pid not in app.by_id:
                    return self._json({'error': 'unknown piece', 'id': pid}, 404)
                try:
                    rows = app.annotations.list(pid, self._qs('status'))
                except ValueError as exc:
                    return self._json({'error': 'bad annotation query',
                                       'detail': str(exc)}, 400)
                return self._json({'ok': True, 'annotations': rows})

            if path == '/api/annotations/context':
                pid = self._qs('piece') or ''
                if not pid:
                    return self._json({'error': 'missing piece'}, 400)
                if pid not in app.by_id:
                    return self._json({'error': 'unknown piece', 'id': pid}, 404)
                try:
                    return self._json(app.annotations.context(pid))
                except ValueError as exc:
                    return self._json({'error': 'bad annotation query',
                                       'detail': str(exc)}, 400)

            if path == '/api/health':
                return self._json({'ok': True, 'pieces': len(app.pieces),
                                   'root': str(app.paths.root),
                                   'data': str(app.paths.data.resolve()),
                                   'studio': True,
                                   'version': CACHE_SCHEMA,
                                   'preview': app.paths.soundfont is not None
                                              and app.paths.fluidsynth is not None,
                                   'numpy': align.available().get('numpy')})
            if path == '/api/pieces':
                return self._json([p.to_dict() for p in app.pieces])
            if path == '/api/instruments':
                return self._json({'programs': instruments.GM_PROGRAMS,
                                   'categories': instruments.GM_CATEGORIES,
                                   'drums': instruments.DRUM_NAMES})
            if path == '/api/ops':
                return self._json({'ops': ops.op_menu(),
                                   'snaps': ['off', '1/64', '1/32', '1/16', '1/8',
                                             '1/4', '1/2', 'bar']})
            if path == '/api/rev':
                return self._json({
                    'rev': app.rev,
                    'files': {p.id: file_rev(p.midi) for p in app.pieces}
                })

            if path.startswith('/api/piece/'):
                pid = path[len('/api/piece/'):]
                try:
                    return self._json(app.load(pid))
                except KeyError:
                    return self._json({'error': 'unknown piece', 'id': pid}, 404)

            if path == '/api/reload':
                pid = self._qs('id') or ''
                if not pid:
                    return self._json({'error': 'missing id'}, 400)
                app.invalidate(pid)
                try:
                    d = app.load(pid)
                except KeyError:
                    return self._json({'error': 'unknown piece'}, 404)
                return self._json({'ok': True, 'duration': d['duration'],
                                   'note_count': d['note_count'],
                                   'tracks': len(d['tracks'])})

            if path == '/api/peaks':
                pid = self._qs('id') or ''
                p = app.by_id.get(pid)
                if not p:
                    return self._json({'error': 'unknown piece'}, 404)
                if not p.audio:
                    return self._json({'ok': False, 'detail': 'no audio'})
                cache = app.paths.cache / ('peaks-' + _safe(pid) + '.json')
                try:
                    if cache.exists() and cache.stat().st_mtime >= p.audio.stat().st_mtime:
                        return self._json(json.loads(cache.read_text(encoding='utf-8')))
                except (OSError, ValueError):
                    pass
                res = peaksmod.peaks(p.audio, buckets=1600)
                if res.get('ok'):
                    try:
                        cache.write_text(json.dumps(res), encoding='utf-8')
                    except OSError:
                        pass
                return self._json(res)

            if path == '/api/offset':
                pid = self._qs('id') or ''
                force = self._qs('force') in ('1', 'true')
                return self._json(app.get_offset(pid, force=force))

            if path.startswith('/audio/'):
                pid = path[len('/audio/'):]
                p = app.by_id.get(pid)
                if not p or not p.audio:
                    return self._json({'error': 'no audio'}, 404)
                return self._file(p.audio)

            if path == '/api/sample-bindings':
                pid = self._qs('piece') or self._qs('id') or ''
                try:
                    return self._json({'ok': True,
                                       'bindings': app.sample_bindings(pid)})
                except KeyError:
                    return self._json({'error': 'unknown piece'}, 404)

            if path == '/api/sample-info':
                try:
                    return self._json({'ok': True, **samples.inspect_source(
                        app.paths.root, self._qs('source'))})
                except FileNotFoundError as exc:
                    return self._json({'error': 'missing sample',
                                       'detail': str(exc)}, 404)
                except ValueError as exc:
                    return self._json({'error': 'invalid sample',
                                       'detail': str(exc)}, 400)
            if path == '/api/samples':
                return self._json({'ok': True,
                                   'files': samples.list_sources(app.paths.root)})

            if path == '/api/track-samples':
                pid = self._qs('piece') or self._qs('id') or ''
                try:
                    return self._json({'ok': True,
                                       'bindings': app.track_bindings(pid)})
                except KeyError:
                    return self._json({'error': 'unknown piece'}, 404)

            if path == '/api/sample':
                try:
                    track = self._qs('track')
                    if track not in (None, ''):
                        sample = app.track_sample_file(self._qs('piece'), int(track))
                    else:
                        sample = app.sample_file(self._qs('piece'), self._qs('note'))
                except (ValueError, TypeError):
                    sample = None   # bound source vanished or left the root
                if sample is None:
                    return self._json({'error': 'missing sample'}, 404)
                return self._file(sample)

            if path == '/api/pending_edits':
                return self._json({'ok': True, 'edits': app.pending,
                                   'seq': app.pending_seq})

            if path == '/api/room':
                since = int(self._qs('since', '0') or 0)
                seq, msgs = app.room.since(since)
                return self._json({'ok': True, 'seq': seq, 'messages': msgs})

            if path == '/api/inbox':
                since = int(self._qs('since', '0') or 0)
                wait = float(self._qs('wait', '25') or 25)
                seq, msgs, timed_out = app.room.wait(since, wait)
                return self._json({'ok': True, 'seq': seq, 'messages': msgs,
                                   'timed_out': timed_out})

            if path == '/api/preview':
                return self._preview()
            if path == '/api/preview_range':
                return self._preview_range()
            if path == '/api/stems':
                return self._stems()
            if path == '/api/history':
                pid = self._qs('id') or ''
                if not pid:
                    return self._json({'error': 'missing id'}, 400)
                return self._json(visible_history(app, pid))
            if path == '/api/project':
                pid = self._qs('id') or ''
                if not pid:
                    return self._json({'error': 'missing id'}, 400)
                return self._json(visible_history(app, pid))
            if path.startswith('/previewfile/'):
                rel = path[len('/previewfile/'):]
                if '..' in rel or rel.startswith('/'):
                    return self._json({'error': 'bad path'}, 400)
                return self._file(app.paths.previews / rel)

            return self._json({'error': 'not found', 'path': path}, 404)

        # ---- audio preview ----
        def _need_preview(self):
            if not (app.paths.soundfont and app.paths.fluidsynth):
                self._json({'error': 'preview unavailable',
                            'detail': 'No soundfont / FluidSynth found. Set '
                                      'AIMUSIC_SOUNDFONT and AIMUSIC_FLUIDSYNTH, '
                                      'or drop GM.sf2 next to your music.'}, 503)
                return False
            return True

        def _preview(self):
            pid = self._qs('id') or ''
            p = app.by_id.get(pid)
            if not p:
                return self._json({'error': 'unknown piece'}, 404)
            if not self._need_preview():
                return
            mute = [x for x in (self._qs('mute') or '').split(',') if x.strip()]
            solo = [x for x in (self._qs('solo') or '').split(',') if x.strip()]
            gains = parse_gains(self._qs('gains'))
            src = p.midi
            tag = ''
            if mute or solo or gains:
                tag = '--mix-' + ('m' + '-'.join(mute) if mute else '')
                tag += ('s' + '-'.join(solo) if solo else '')
                if gains:
                    tag += 'g' + str(abs(hash(tuple(sorted(gains.items())))) % 65536)
                mixed = app.paths.previews / (_safe(pid) + tag + '.src.mid')
                if gains:
                    ok, msg = apply_mix(p.midi, mixed, mute=mute, solo=solo,
                                        gains=gains)
                else:
                    ok, msg = filter_tracks(p.midi, mixed, mute=mute, solo=solo)
                if not ok:
                    return self._json({'error': 'mix failed', 'detail': msg}, 500)
                src = mixed
            out = app.paths.previews / (_safe(pid) + tag + '.wav')
            if (not out.exists()) or out.stat().st_mtime < src.stat().st_mtime:
                ok, _, msg = render_preview(src, out, app.paths.soundfont,
                                            app.paths.fluidsynth)
                if not ok:
                    return self._json({'error': 'render failed', 'detail': msg}, 500)
            return self._json({'ok': True, 'url': '/previewfile/' + out.name,
                               'bytes': out.stat().st_size,
                               'muted': mute, 'solo': solo})

        def _stems(self):
            pid = self._qs('id') or ''
            p = app.by_id.get(pid)
            if not p:
                return self._json({'error': 'unknown piece'}, 404)
            if not self._need_preview():
                return
            mute = [x for x in (self._qs('mute') or '').split(',') if x.strip()]
            solo = [x for x in (self._qs('solo') or '').split(',') if x.strip()]
            gains = parse_gains(self._qs('gains'))
            out_dir = app.paths.previews / 'stems' / _safe(pid)
            res = render_stems(p.midi, out_dir, app.paths.soundfont,
                               app.paths.fluidsynth, mute=mute, solo=solo,
                               gains=gains)
            if not res.get('ok'):
                return self._json({'error': 'stem render failed',
                                   'detail': res.get('detail')}, 500)
            base = f'/previewfile/stems/{urllib.parse.quote(_safe(pid))}/'
            for s in res['stems']:
                s['url'] = base + Path(s['path']).name
            mix = res.get('mix')
            return self._json({
                'ok': True,
                'stems': [{k: v for k, v in s.items() if k != 'path'}
                          for s in res['stems']],
                'mix_url': base + Path(mix).name if mix else None,
                'detail': res.get('detail'),
            })

        def _preview_range(self):
            pid = self._qs('id') or ''
            p = app.by_id.get(pid)
            if not p:
                return self._json({'error': 'unknown piece'}, 404)
            if not self._need_preview():
                return
            try:
                a = float(self._qs('start', '0') or 0)
                b = float(self._qs('end', '0') or 0)
            except ValueError:
                return self._json({'error': 'bad start/end'}, 400)
            if b <= a:
                return self._json({'error': 'end must be after start'}, 400)
            full = app.paths.previews / (_safe(pid) + '.wav')
            if (not full.exists()) or full.stat().st_mtime < p.midi.stat().st_mtime:
                ok, _, msg = render_preview(p.midi, full, app.paths.soundfont,
                                            app.paths.fluidsynth)
                if not ok:
                    return self._json({'error': 'render failed', 'detail': msg}, 500)
            out = app.paths.previews / f'{_safe(pid)}--{int(a * 1000)}-{int(b * 1000)}.wav'
            ok, msg = trim_wav(full, out, a, b)
            if not ok:
                return self._json({'error': 'trim failed', 'detail': msg}, 500)
            return self._json({'ok': True, 'url': '/previewfile/' + out.name,
                               'bytes': out.stat().st_size,
                               'start': a, 'end': b})

        # ---- POST ----
        def do_POST(self):
            u = urllib.parse.urlparse(self.path)

            if u.path == '/api/import-sample':
                try:
                    raw = self._body()
                except ValueError as e:
                    return self._json({'error': str(e)}, 413)
                if not raw:
                    return self._json({'error': 'empty file'}, 400)
                name = _safe(self._qs('name') or 'sample.wav')
                ext = Path(name).suffix.lower()
                if ext not in samples.AUDIO_EXT:
                    return self._json({'error': 'unsupported sample type',
                                       'detail': 'use wav/mp3/ogg/flac/m4a'}, 400)
                folder = app.paths.root / 'samples'
                folder.mkdir(parents=True, exist_ok=True)
                target = folder / name
                n = 1
                while target.exists():
                    target = folder / f'{Path(name).stem}-{n}{ext}'
                    n += 1
                target.write_bytes(raw)
                source = target.relative_to(app.paths.root).as_posix()
                return self._json({'ok': True, 'source': source,
                                   'bytes': len(raw)})
            if u.path == '/api/upload':
                try:
                    raw = self._body()
                except ValueError as e:
                    return self._json({'error': str(e)}, 413)
                name = _safe(self._qs('name') or 'import.mid')
                if not name.lower().endswith(('.mid', '.midi')):
                    name += '.mid'
                target = app.paths.imports / f'{_stamp()}-{name}'
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(raw)
                p = app.register(target, group='imports')
                return self._json({'ok': True, 'piece_id': p.id,
                                   'bytes': len(raw), 'path': str(target)})

            try:
                data = json.loads(self._body() or b'{}')
            except Exception:
                return self._json({'error': 'bad json'}, 400)

            if u.path in ('/api/proposals', '/api/proposals/decision', '/api/proposals/audio'):
                if not isinstance(data, dict):
                    return self._json({'error': 'request must be an object'}, 400)
                if u.path.endswith(('/decision', '/audio')) and (
                    self.headers.get('Origin') != f"http://{self.headers.get('Host', '')}"
                    or self.headers.get_content_type() != 'application/json'
                ):
                    return self._json({'error': 'open the local Studio page to review'}, 403)
                try:
                    if u.path == '/api/proposals':
                        result = app.propose(str(data.get('piece') or ''), data.get('base'),
                                             data.get('summary'), data.get('patch'))
                        return self._json({'ok': True, 'proposal': result}, 201)
                    if u.path.endswith('/audio'):
                        if 'sketch' in data:
                            notes = app.sketch(str(data.get('id') or ''), data['sketch'])
                            return self._json({'ok': True, 'notes': notes})
                        if not self._need_preview():
                            return
                        try:
                            pair = app.compare_audio(str(data.get('id') or ''),
                                                     data.get('start'), data.get('seconds'))
                        except ConflictError:
                            raise
                        except (OSError, RuntimeError) as exc:
                            return self._json({'error': 'preview unavailable', 'detail': str(exc)}, 503)
                        return self._json({'ok': True, **pair})
                    result = app.decide(str(data.get('id') or ''), data.get('decision'))
                    return self._json({'ok': True, 'proposal': result})
                except KeyError:
                    return self._json({'error': 'unknown piece or proposal'}, 404)
                except ConflictError as exc:
                    return self._json({'error': 'conflict', 'detail': str(exc)}, 409)
                except (ValueError, TypeError, EOFError, OverflowError) as exc:
                    return self._json({'error': 'proposal rejected', 'detail': str(exc)}, 400)
                except OSError:
                    return self._json({'error': 'could not read or save MIDI'}, 500)

            if u.path in ('/api/annotations', '/api/annotations/decision'):
                if not isinstance(data, dict):
                    return self._json({'error': 'request must be an object'}, 400)
                try:
                    if u.path == '/api/annotations':
                        return self._annotation_save(data)
                    return self._annotation_decision(data)
                except OSError:
                    return self._json({'error': '无法保存标记，请检查本地存储'}, 500)

            if u.path == '/api/sample-bindings':
                if not isinstance(data, dict):
                    return self._json({'error': 'request must be an object'}, 400)
                pid = str(data.get('piece') or '')
                try:
                    if 'remove' in data:
                        if not isinstance(data['remove'], bool):
                            raise ValueError('remove must be a boolean')
                        if data['remove']:
                            return self._json(app.remove_binding(
                                pid, data.get('note_id') or data.get('note')))
                    return self._json({'ok': True,
                                       'binding': app.save_binding(pid, data)})
                except KeyError:
                    return self._json({'error': 'unknown piece'}, 404)
                except (ValueError, TypeError) as exc:
                    return self._json({'error': 'invalid binding',
                                       'detail': str(exc)}, 400)

            if u.path == '/api/track-samples':
                if not isinstance(data, dict):
                    return self._json({'error': 'request must be an object'}, 400)
                pid = str(data.get('piece') or '')
                try:
                    if 'remove' in data:
                        if not isinstance(data['remove'], bool):
                            raise ValueError('remove must be a boolean')
                        if data['remove']:
                            return self._json(app.remove_track_binding(
                                pid, data.get('track')))
                    return self._json({'ok': True,
                                       'binding': app.save_track_binding(pid, data)})
                except KeyError:
                    return self._json({'error': 'unknown piece'}, 404)
                except (ValueError, TypeError) as exc:
                    return self._json({'error': 'invalid track binding',
                                       'detail': str(exc)}, 400)
            if u.path == '/api/say':
                text = str(data.get('text') or '').strip()
                if not text:
                    return self._json({'error': 'empty'}, 400)
                m = app.room.add(str(data.get('from') or 'human'), text,
                                 str(data.get('kind') or 'text'), data.get('payload'))
                return self._json({'ok': True, 'message': m})

            if u.path == '/api/pending_edits':
                app.pending = list(data.get('edits') or [])
                app.pending_seq += 1
                return self._json({'ok': True, 'count': len(app.pending),
                                   'seq': app.pending_seq})

            if u.path in ('/api/save_edits', '/api/patch'):
                pid = str(data.get('piece') or '')
                patch = data.get('patch')
                if patch is None:                     # back-compat with the old UI
                    patch = {'updates': data.get('edits') or []}
                if not isinstance(patch, dict):
                    return self._json({'error': 'bad patch'}, 400)
                if not any(patch.get(k) for k in ('updates', 'deletes', 'adds',
                                                  'track_edits', 'cc_edits',
                                                  'meta_edits')):
                    return self._json({'error': 'empty patch'}, 400)
                out = data.get('out') or {}
                try:
                    res = app.apply_patch(pid, patch, out_dir=out.get('dir'),
                                          out_name=out.get('name'),
                                          base=data.get('base') or None)
                except KeyError:
                    return self._json({'error': 'unknown piece'}, 404)
                except (ConflictError, FileExistsError) as e:
                    return self._json({
                        'error': 'conflict',
                        'detail': str(e),
                        'current_rev': file_rev(app.by_id[pid].midi),
                        'hint': 'file changed since you loaded it; reload first'
                    }, 409)
                except ValueError as e:
                    return self._json({'error': 'patch rejected', 'detail': str(e)}, 400)
                except Exception as e:                # noqa: BLE001
                    return self._json({'error': 'save failed', 'detail': str(e)}, 500)
                return self._json(res)

            if u.path == '/api/transform':
                notes = data.get('notes') or []
                op = str(data.get('op') or '')
                params = data.get('params') or {}
                if not isinstance(notes, list) or not notes:
                    return self._json({'error': 'no notes'}, 400)
                try:
                    after = ops.apply(notes, op, **params)
                except (ValueError, TypeError) as e:
                    return self._json({'error': 'transform failed',
                                       'detail': str(e)}, 400)
                return self._json({'ok': True, 'notes': after,
                                   'before': len(notes), 'after': len(after),
                                   'changed': sum(1 for a, b in zip(after, notes)
                                                  if a != b)})

            if u.path == '/api/notation':
                pid = str(data.get('piece') or '')
                try:
                    doc = app.load(pid)
                except KeyError:
                    return self._json({'error': 'unknown piece'}, 404)
                tr = data.get('track')
                filters = {'tracks': [int(tr)]} if tr is not None else {}
                notes = ops.select(doc, **filters)
                bars = [[b[5], b[6]] for b in (doc.get('bars') or [])
                        if len(b) > 6]
                # grand staff: upper (treble) / lower (bass), split at middle C
                upper = [n for n in notes if int(n['pitch']) >= 60]
                lower = [n for n in notes if int(n['pitch']) < 60]
                staves = []
                for clef, part in (('treble', upper), ('bass', lower)):
                    if not part:
                        continue
                    lay = notation.layout(part, doc['tpb'], bars=bars,
                                          clef=clef)
                    lay['clef'] = clef
                    staves.append(lay)
                total = sum(len(s['notes']) for s in staves)
                return self._json({'ok': True, 'track': tr, 'staves': staves,
                                   'tpb': doc['tpb'], 'note_count': total})

            if u.path == '/api/key':
                pid = str(data.get('piece') or '')
                try:
                    doc = app.load(pid)
                except KeyError:
                    return self._json({'error': 'unknown piece'}, 404)
                notes = ops.notes_from_doc(doc)
                return self._json(theory.detect_key(notes))

            if u.path == '/api/chord':
                spec = str(data.get('spec') or '')
                try:
                    chord = theory.chord_from_spec(spec, int(data.get('octave') or 4))
                except ValueError as e:
                    return self._json({'error': 'bad chord', 'detail': str(e)}, 400)
                start = int(data.get('start_tick') or 0)
                dur = max(1, int(data.get('duration_ticks') or 480))
                vel = max(1, min(127, int(data.get('velocity') or 90)))
                track = int(data.get('track') or 0)
                channel = int(data.get('channel') or 0)
                chord['notes'] = [
                    {'track': track, 'start_tick': start, 'duration_ticks': dur,
                     'pitch': p, 'velocity': vel, 'channel': channel, 'id': None}
                    for p in chord['pitches']]
                chord['ok'] = True
                return self._json(chord)

            if u.path == '/api/theory':
                try:
                    return self._json({'ok': True,
                                       'scales': sorted(theory.SCALES),
                                       'chord_qualities': sorted(theory.CHORDS),
                                       'current_key': theory.detect_key(
                                           ops.notes_from_doc(app.load(
                                               str(data.get('piece') or ''))))
                                       if data.get('piece') else None})
                except KeyError:
                    return self._json({'error': 'unknown piece'}, 404)

            if u.path == '/api/select':
                pid = str(data.get('piece') or '')
                try:
                    doc = app.load(pid)
                except KeyError:
                    return self._json({'error': 'unknown piece'}, 404)
                filters = dict(data.get('filters') or {})
                notes = ops.select(doc, **filters)
                return self._json({'ok': True, 'notes': notes,
                                   'count': len(notes)})

            if u.path == '/api/offset':
                pid = str(data.get('id') or '')
                if 'offset' in data:
                    return self._json(app.set_offset(
                        pid, float(data['offset']),
                        source=str(data.get('source') or 'manual')))
                return self._json(app.get_offset(pid, force=bool(data.get('force'))))

            if u.path == '/api/project':
                pid = str(data.get('id') or '')
                if not pid:
                    return self._json({'error': 'missing id'}, 400)
                if 'settings' in data:
                    saved = app.save_settings(pid, data.get('settings') or {})
                    return self._json({'ok': True, 'source': saved['root'],
                                       'settings': saved['settings']})
                return self._json(visible_history(app, pid))

            if u.path == '/api/open':
                raw = str(data.get('path') or '')
                if not raw:
                    return self._json({'error': 'missing path'}, 400)
                cand = Path(raw)
                if not cand.is_absolute():
                    cand = app.paths.root / cand
                cand = cand.expanduser().resolve()
                if not cand.exists() or cand.suffix.lower() not in ('.mid', '.midi'):
                    return self._json({'error': 'not a midi file', 'path': str(cand)}, 404)
                p = app.register(cand, group='imports')
                return self._json({'ok': True, 'piece_id': p.id, 'title': p.title})

            if u.path == '/api/export':
                name = _safe(str(data.get('name') or 'selection'))
                if not name.endswith('.json'):
                    name += '.json'
                target = app.paths.outbox / name
                target.write_text(json.dumps(data.get('payload'), ensure_ascii=False,
                                             indent=2), encoding='utf-8')
                return self._json({'ok': True, 'path': str(target),
                                   'bytes': target.stat().st_size})

            if u.path == '/api/export_midi':
                return self._export_midi(data)

            return self._json({'error': 'not found'}, 404)

        def _export_midi(self, data):
            """Cut the selected notes out into a standalone .mid (source untouched)."""
            import mido
            pid = str(data.get('piece_id') or '')
            p = app.by_id.get(pid)
            if not p:
                return self._json({'error': 'unknown piece'}, 404)
            notes = data.get('notes') or []
            if not notes:
                return self._json({'error': 'no notes selected'}, 400)
            tpb = int(data.get('tpb') or 480)

            mid = mido.MidiFile(ticks_per_beat=tpb)
            meta = mido.MidiTrack()
            mid.tracks.append(meta)
            meta.append(mido.MetaMessage('track_name',
                                         name=str(data.get('piece') or 'selection'),
                                         time=0))
            start0 = min(float(n['start']) for n in notes)
            by_track: dict[str, list] = {}
            for n in notes:
                by_track.setdefault(str(n['track']), []).append(n)

            for tname, ns in by_track.items():
                tr = mido.MidiTrack()
                mid.tracks.append(tr)
                tr.append(mido.MetaMessage('track_name', name=tname[:64], time=0))
                prog = int(ns[0].get('program') or 0)
                tr.append(mido.Message('program_change', program=max(0, min(127, prog)),
                                       time=0))
                evs = []
                for n in ns:
                    st = round((float(n['start']) - start0) * tpb * 2)
                    dur = max(1, round(float(n['dur']) * tpb * 2))
                    evs.append((max(0, st), 1, int(n['pitch']), int(n['vel'])))
                    evs.append((max(0, st) + dur, 0, int(n['pitch']), 0))
                evs.sort(key=lambda e: (e[0], e[1]))
                prev = 0
                for tick, is_on, pitch, vel in evs:
                    delta = max(0, tick - prev)
                    prev = tick
                    if is_on:
                        tr.append(mido.Message('note_on', note=pitch,
                                               velocity=max(1, vel), time=delta))
                    else:
                        tr.append(mido.Message('note_off', note=pitch, velocity=0,
                                               time=delta))

            name = _safe(str(data.get('piece') or 'sel')) +                 f'--sel-{time.strftime("%H%M%S")}.mid'
            out = app.paths.outbox / name
            out.parent.mkdir(parents=True, exist_ok=True)
            mid.save(str(out))
            return self._json({'ok': True, 'path': str(out),
                               'bytes': out.stat().st_size,
                               'notes': len(notes)})

    return H


def serve(paths: Paths, pieces: list[library.Piece], host='127.0.0.1',
          port=8770, port_tries=12) -> ThreadingHTTPServer:
    app = App(paths, pieces)
    handler = make_handler(app)
    last = None
    for i in range(port_tries):
        try:
            srv = ThreadingHTTPServer((host, port + i), handler)
            srv.app = app            # so callers can reach the same state
            return srv
        except OSError as e:
            last = e
    raise SystemExit(f'no free port in {port}-{port + port_tries - 1}: {last}')
