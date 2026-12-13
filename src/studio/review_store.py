"""Single-writer review snapshots scoped to one Studio library by the caller."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

from .collaboration import MAX_FINISHED, MAX_MIDI_BYTES, MAX_PENDING, Proposal


def _digest(items: list) -> str:
    data = json.dumps(items, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(data.encode('utf-8')).hexdigest()


def read_snapshot(path: Path) -> list:
    """Only an absent snapshot means a fresh queue. Never overwrite a bad one on load."""
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return []
    try:
        doc = json.loads(data.decode('utf-8'))
        if not isinstance(doc, dict) or doc.get('version') != 1:
            raise ValueError('unsupported snapshot format')
        items = doc.get('items')
        if not isinstance(items, list) or doc.get('sha256') != _digest(items):
            raise ValueError('invalid items or checksum mismatch')
        return items
    except (ValueError, RecursionError) as exc:
        raise ValueError(f'cannot restore {path.name}: {exc}') from exc


def write_snapshot(path: Path, items: list) -> None:
    """Close the same-directory temporary file before replacing on Windows."""
    if not items and not path.exists():
        return
    try:
        doc = {'version': 1, 'items': items, 'sha256': _digest(items)}
    except (TypeError, RecursionError) as exc:
        raise ValueError(f'cannot serialize {path.name}: {exc}') from exc
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                             prefix=path.name + '.', suffix='.tmp', delete=False)
    try:
        with tmp:
            json.dump(doc, tmp, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, path)
    except BaseException:
        Path(tmp.name).unlink(missing_ok=True)
        raise


def _validate(proposal: Proposal) -> str:
    info, changes = proposal.info, proposal.id_changes
    if not isinstance(info, dict) or not isinstance(changes, dict):
        raise ValueError('invalid proposal record')
    uid = info.get('id')
    # The writer incorporates this id into the accepted MIDI filename.
    if not isinstance(uid, str) or not re.fullmatch(r'[a-zA-Z0-9_-]+', uid):
        raise ValueError('invalid proposal id')
    if (info.get('status') not in ('pending', 'accepted', 'rejected')
            or not isinstance(info.get('piece'), str) or not info['piece']
            or not isinstance(info.get('title'), str)
            or not isinstance(info.get('counts'), dict)
            or not isinstance(info.get('preview'), dict)
            or not isinstance(proposal.source_hash, str)
            or info.get('base') != proposal.source_hash):
        raise ValueError('invalid proposal metadata')
    mapping = changes.get('id_map')
    if (not isinstance(mapping, dict)
            or not all(isinstance(k, str) and isinstance(v, str) for k, v in mapping.items())
            or any(not isinstance(ids, list) or not all(isinstance(i, str) for i in ids)
                   for ids in (changes.get('deleted_ids'), changes.get('added_ids', [])))):
        raise ValueError('invalid proposal note mapping')
    if info['status'] == 'pending' and (
            not isinstance(proposal.raw, bytes) or not 0 < len(proposal.raw) <= MAX_MIDI_BYTES):
        raise ValueError('missing or oversized candidate MIDI')
    return uid


class ReviewStore:
    """Store proposals in insertion order. Studio serializes mutations under its save lock."""

    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / 'proposals.json'

    def load_proposals(self) -> dict[str, Proposal]:
        proposals = {}
        try:
            for item in read_snapshot(self.path):
                info = item['info']
                raw = b''
                if info['status'] == 'pending':
                    raw = base64.b64decode(item['raw'], validate=True)
                elif 'raw' in item:
                    raise ValueError('decided proposal contains candidate bytes')
                proposal = Proposal(info, item['source_hash'], raw, item['id_changes'])
                uid = _validate(proposal)
                if uid in proposals:
                    raise ValueError('duplicate proposal id')
                proposals[uid] = proposal
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f'invalid proposals.json: {exc}') from exc
        self._check_capacity(proposals)
        return proposals

    @staticmethod
    def _check_capacity(proposals):
        pending = sum(p.info['status'] == 'pending' for p in proposals.values())
        if pending > MAX_PENDING or len(proposals) - pending > MAX_FINISHED:
            raise ValueError('proposal queue exceeds capacity')

    def save_proposals(self, proposals: dict[str, Proposal]) -> None:
        self._check_capacity(proposals)
        items = []
        for uid, proposal in proposals.items():
            if uid != _validate(proposal):
                raise ValueError('proposal key does not match id')
            item = {'info': proposal.info, 'source_hash': proposal.source_hash,
                    'id_changes': proposal.id_changes}
            if proposal.info['status'] == 'pending':
                item['raw'] = base64.b64encode(proposal.raw).decode('ascii')
            items.append(item)
        write_snapshot(self.path, items)
