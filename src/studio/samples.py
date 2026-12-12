# -*- coding: utf-8 -*-
"""Sample bindings: validate a source under the music root and decorate it for the UI."""
from __future__ import annotations

import wave
from pathlib import Path
from urllib.parse import urlencode

from . import project

AUDIO_EXT = {'.wav', '.mp3', '.ogg', '.flac', '.m4a'}


def normalize_source(root, source):
    if not isinstance(source, str) or not source.strip():
        raise ValueError('source is required')
    raw = source.strip().replace('\\', '/')
    if raw.startswith('/') or ':' in raw.split('/')[0]:
        raise ValueError('source must be relative to the music root')
    base = Path(root).resolve()
    path = (base / raw).resolve()
    if not path.is_relative_to(base):
        raise ValueError('source must stay inside the music root')
    if not path.is_file():
        raise ValueError('sample file not found')
    if path.suffix.lower() not in AUDIO_EXT:
        raise ValueError('unsupported sample type')
    return path, path.relative_to(base).as_posix()




def list_sources(root, limit: int = 500) -> list[str]:
    """Audio files under the music root, as sorted relative POSIX paths."""
    base = Path(root).resolve()
    out: list[str] = []
    try:
        for path in sorted(base.rglob('*')):
            if len(out) >= limit:
                break
            if not path.is_file() or path.suffix.lower() not in AUDIO_EXT:
                continue
            try:
                rel = path.resolve().relative_to(base)
            except (OSError, ValueError):
                continue
            out.append(rel.as_posix())
    except OSError:
        return out
    return out



def inspect_source(root, source) -> dict:
    """Metadata an agent can read when it cannot hear the audio."""
    try:
        path, rel = normalize_source(root, source)
    except ValueError as exc:
        if 'not found' in str(exc):
            raise FileNotFoundError(str(exc)) from None
        raise
    info = {'source': rel, 'bytes': path.stat().st_size,
            'extension': path.suffix.lower()}
    if path.suffix.lower() == '.wav':
        try:
            with wave.open(str(path), 'rb') as handle:
                info.update({
                    'channels': handle.getnchannels(),
                    'sample_rate': handle.getframerate(),
                    'frames': handle.getnframes(),
                    'duration_sec': round(handle.getnframes() /
                                          max(1, handle.getframerate()), 4),
                })
        except (wave.Error, EOFError):
            info['error'] = 'not a readable wav'
    return info

def normalize_binding(root, body: dict) -> dict:
    _path, rel = normalize_source(root, body.get('source'))
    try:
        gain = float(body.get('gain', 1.0))
    except (TypeError, ValueError):
        raise ValueError('gain must be a number') from None
    if not 0.0 <= gain <= 2.0:
        raise ValueError('gain must be between 0 and 2')
    shift = body.get('pitch_shift_semitones', 0)
    if type(shift) is not int or not -24 <= shift <= 24:
        raise ValueError('pitch_shift_semitones must be an integer in -24..24')
    try:
        offset = float(body.get('offset_sec', 0.0))
    except (TypeError, ValueError):
        raise ValueError('offset_sec must be a number') from None
    if not 0.0 <= offset <= 3600.0:
        raise ValueError('offset_sec must be between 0 and 3600')
    loop = body.get('loop', False)
    if not isinstance(loop, bool):
        raise ValueError('loop must be a boolean')
    return {'source': rel, 'gain': gain, 'pitch_shift_semitones': shift,
            'offset_sec': offset, 'loop': loop}


def with_urls(data_dir, piece_id: str) -> dict:
    bindings = project.load_bindings(data_dir, piece_id)
    out = {}
    for note_id, spec in bindings.items():
        row = dict(spec) if isinstance(spec, dict) else {'source': str(spec)}
        row['url'] = '/api/sample?' + urlencode({'piece': piece_id, 'note': note_id})
        out[str(note_id)] = row
    return out


def resolve(data_dir, piece_id: str, note_id: str):
    bindings = project.load_bindings(data_dir, piece_id)
    spec = bindings.get(str(note_id))
    if not isinstance(spec, dict):
        return None, None
    return spec, spec.get('source')




def normalize_track_binding(root, body: dict) -> dict:
    spec = normalize_binding(root, body)
    root_pitch = body.get('root_pitch', 60)
    if type(root_pitch) is not int or not 0 <= root_pitch <= 127:
        raise ValueError('root_pitch must be an integer in 0..127')
    spec['root_pitch'] = root_pitch
    return spec


def track_with_urls(data_dir, piece_id: str) -> dict:
    bindings = project.load_track_bindings(data_dir, piece_id)
    out = {}
    for index, spec in bindings.items():
        row = dict(spec) if isinstance(spec, dict) else {'source': str(spec)}
        row['url'] = track_url_for(piece_id, index)
        out[str(index)] = row
    return out


def resolve_track(data_dir, piece_id: str, track_index):
    bindings = project.load_track_bindings(data_dir, piece_id)
    spec = bindings.get(str(track_index))
    if not isinstance(spec, dict):
        return None, None
    return spec, spec.get('source')


def track_url_for(piece_id: str, track_index) -> str:
    return '/api/sample?' + urlencode({'piece': piece_id, 'track': str(track_index)})

def url_for(piece_id: str, note_id: str) -> str:
    return '/api/sample?' + urlencode({'piece': piece_id, 'note': note_id})
