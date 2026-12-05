"""Discover what's in the music library, without assuming a directory layout.

Rule (any of these makes a pair):
  * audio/<name>.wav   + midi/<name>.mid
  * <dir>/<name>.wav   + <dir>/<name>.mid
  * <dir>/midi/*.mid   + <dir>/*.wav        (render-output layout)

You can also point at a single file and skip discovery entirely.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

AUDIO_EXT = {'.wav', '.mp3', '.flac', '.ogg', '.m4a'}
MIDI_EXT = {'.mid', '.midi'}

# Directories that are almost never what you want in the picker.
SKIP_DIRS = {
    'archive', 'archives', 'backup', 'backups', 'old', 'trash', 'tmp', 'temp',
    'node_modules', '.git', '__pycache__', '.venv', 'venv', '.aimusic-studio',
    'output-pre', 'output-pre-fix', '_旧版留档', '旧版', '备份',
    'workspace-temp', 'scratch', 'sandbox', 'probe', 'probes', 'stems',
}
SKIP_PREFIXES = ('output-pre', '_旧', '.', '~')


def _skip(parts) -> bool:
    for part in parts:
        low = part.lower()
        if low in SKIP_DIRS:
            return True
        if any(low.startswith(p) for p in SKIP_PREFIXES if p):
            return True
    return False


@dataclass
class Piece:
    id: str
    title: str
    midi: Path
    audio: Path | None
    group: str

    def to_dict(self) -> dict:
        return {'id': self.id, 'title': self.title, 'stem': self.midi.stem,
                'has_audio': self.audio is not None, 'group': self.group}


def _slug(p: Path) -> str:
    return re.sub(r'[^\w.-]', '_', str(p.relative_to(p.anchor if p.anchor else '/')))


def _make_id(root: Path, midi: Path) -> str:
    try:
        rel = midi.relative_to(root)
    except ValueError:
        rel = Path(midi.name)
    return str(rel.with_suffix('')).replace('\\', '/')


def discover(root: Path, *, recursive: bool = True) -> list[Piece]:
    if not root.exists():
        return []
    def walk():
        it = root.rglob('*') if recursive else root.glob('*')
        for p in it:
            try:
                rel = p.relative_to(root)
            except ValueError:
                rel = p
            if _skip(rel.parts[:-1]):
                continue
            yield p

    midis = sorted(p for p in walk() if p.suffix.lower() in MIDI_EXT and p.is_file())
    audio_index: dict[str, Path] = {}
    for p in walk():
        if p.suffix.lower() in AUDIO_EXT and p.is_file():
            audio_index.setdefault(p.stem.lower(), p)

    # 同一目录里若有 _full.mid，它才是「整首」，同目录的分轨不单列
    by_dir: dict[Path, list[Path]] = {}
    for m in midis:
        by_dir.setdefault(m.parent, []).append(m)
    keep: list[Path] = []
    for d, group in by_dir.items():
        full = [x for x in group if x.stem.startswith('_full')]
        keep.extend(full if full else group)
    midis = sorted(keep)

    pieces: list[Piece] = []
    for m in midis:
        local = m.with_suffix('.wav')
        aud = local if local.exists() else audio_index.get(m.stem.lower())
        # build/<slug>/midi/_full.mid 这种布局：用 <slug> 去全库找配对音频，标题也用 <slug>
        if m.stem.startswith('_'):
            slug = m.parent.parent.name if m.parent.parent != root else m.stem.lstrip('_')
            if slug and aud is None:
                aud = audio_index.get(slug.lower())
        grp = m.parent.name if m.parent != root else root.name or 'library'
        title = m.stem
        pid = _make_id(root, m)
        if m.stem.startswith('_') and m.parent.parent != root:
            # 用上一级目录名当标题/id，避免一堆同名 _full
            title = m.parent.parent.name
            try:
                pid = str(m.parent.parent.relative_to(root)).replace('\\', '/')
            except ValueError:
                pid = title
        pieces.append(Piece(id=pid, title=title, midi=m, audio=aud, group=grp))
    # 去重（同一 id 只留一条）
    seen, uniq = set(), []
    for p in pieces:
        if p.id in seen:
            continue
        seen.add(p.id)
        uniq.append(p)
    return uniq


def single(midi_path: Path) -> list[Piece]:
    m = Path(midi_path).expanduser().resolve()
    wav = m.with_suffix('.wav')
    return [Piece(id=m.stem, title=m.stem, midi=m,
                  audio=wav if wav.exists() else None, group='single')]
