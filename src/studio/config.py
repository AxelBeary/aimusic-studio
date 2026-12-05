"""Where things live. Everything is guessable; nothing is hard-coded to one machine.

Resolution order for the music library root:
  1. --root on the command line
  2. $AIMUSIC_ROOT
  3. ./music  (if it exists)
  4. current directory

Soundfont / synth are only needed for `preview`; the editor works without them.
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

DATA_DIR_NAME = '.aimusic-studio'


@dataclass
class Paths:
    root: Path                 # music library root (contains midi/, audio/ ...)
    data: Path                 # our own scratch dir (cache, edits, previews)
    soundfont: Path | None
    fluidsynth: Path | None

    @property
    def cache(self) -> Path:
        return self.data / 'cache'

    @property
    def edits(self) -> Path:
        return self.data / 'edits'

    @property
    def previews(self) -> Path:
        return self.data / 'previews'

    @property
    def outbox(self) -> Path:
        return self.data / 'outbox'

    @property
    def imports(self) -> Path:
        return self.data / 'imports'

    def ensure(self) -> 'Paths':
        for p in (self.data, self.cache, self.edits, self.previews,
                  self.outbox, self.imports):
            p.mkdir(parents=True, exist_ok=True)
        return self


def _first_existing(*candidates):
    for c in candidates:
        if not c:
            continue
        p = Path(c).expanduser()
        if p.exists():
            return p
    return None


def _find_on_path(names):
    for n in names:
        w = shutil.which(n)
        if w:
            return Path(w)
    return None


def normalize_path(p: str | os.PathLike) -> Path:
    """Accept MSYS/Git-Bash style paths (`/e/music`) on Windows as well as native ones."""
    s = str(p)
    if os.name == 'nt' and len(s) >= 3 and s[0] == '/' and s[2] == '/':
        drive = s[1].upper()
        if drive.isalpha():
            s = f'{drive}:{s[2:]}'
    return Path(s).expanduser()


def resolve(root: str | os.PathLike | None = None,
            soundfont: str | None = None,
            fluidsynth: str | None = None) -> Paths:
    if root:
        r = normalize_path(root).resolve()
    elif os.environ.get('AIMUSIC_ROOT'):
        r = normalize_path(os.environ['AIMUSIC_ROOT']).resolve()
    elif Path('music').is_dir():
        r = Path('music').resolve()
    else:
        r = Path.cwd()

    data = normalize_path(os.environ.get('AIMUSIC_DATA') or (r / DATA_DIR_NAME))
    if not data.is_absolute():
        data = (r / data).resolve()

    sf = _first_existing(
        soundfont,
        os.environ.get('AIMUSIC_SOUNDFONT'),
        r / 'soundfonts' / 'GM.sf2',
        r / 'GM.sf2',
        r / 'tools' / 'GM.sf2',
    )
    fs = _first_existing(
        fluidsynth,
        os.environ.get('AIMUSIC_FLUIDSYNTH'),
        r / 'tools' / 'fluidsynth' / 'bin' / ('fluidsynth.exe' if os.name == 'nt' else 'fluidsynth'),
    ) or _find_on_path(['fluidsynth'])

    return Paths(root=r, data=data, soundfont=sf, fluidsynth=fs)
