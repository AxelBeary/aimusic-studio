# -*- coding: utf-8 -*-
"""Downsample a .wav into browser-friendly min/max peak buckets.

Only uncompressed PCM .wav files are read, via the standard :mod:`wave`
module; 8-, 16-, 24- and 32-bit samples are supported. Multi-channel audio is
averaged into one mono signal before bucketing. No third-party packages.

The file is streamed in a single pass: each ``wave.readframes()`` call asks
for at most ``CHUNK_BYTES`` (1 MiB = 1,048,576 bytes) of PCM, and every
bucket's min/max is updated as chunks arrive. A long file is therefore never
held in memory as a whole and its samples are never decoded twice.

Public API
----------
peaks(path, buckets=1200) -> dict
    ``{ok, buckets: [[min, max], ...], duration, sr, channels, detail}``
envelope(path, buckets=1200) -> list[float] | None
    One absolute peak (0..1) per bucket.
available() -> dict
    ``{wave: True, formats: ['.wav']}``
"""
from __future__ import annotations

import array
import math
import struct
import sys
from pathlib import Path

try:
    import wave as _wave
except Exception:  # pragma: no cover - CPython always ships wave
    _wave = None

CHUNK_BYTES = 1 << 20          # 1 MiB of PCM per readframes() call
_SUFFIXES = ('.wav',)


def available() -> dict:
    """Report what this module can decode: ``wave`` plus the .wav suffix."""
    return {'wave': _wave is not None, 'formats': list(_SUFFIXES)}


def peaks(path, buckets: int = 1200) -> dict:
    """Return min/max peak buckets for a .wav file.

    Each bucket is ``[min, max]`` in [-1, 1], rounded to 3 decimals. Bucket
    count is ``min(buckets, frames)``, so it never exceeds the frame count
    and is never 0. The file is read once, in 1 MiB chunks (CHUNK_BYTES);
    8-bit unsigned samples are offset by 128, other widths use signed PCM.
    Bad, empty, non-.wav or 0-frame input returns ``ok=False`` with a
    ``detail`` string instead of raising. ``buckets <= 0`` raises
    ValueError.
    """
    want = _check_buckets(buckets)
    result = {'ok': False, 'buckets': [], 'duration': 0.0,
              'sr': 0, 'channels': 0, 'detail': ''}
    if _wave is None:  # pragma: no cover
        result['detail'] = 'the standard wave module is unavailable'
        return result

    source = Path(path)
    if source.suffix.lower() not in _SUFFIXES:
        result['detail'] = ('unsupported format %s; only .wav'
                            % (source.suffix or '(none)'))
        return result
    try:
        handle = _wave.open(str(source), 'rb')
    except FileNotFoundError:
        result['detail'] = 'file not found: %s' % source
        return result
    except Exception as exc:
        result['detail'] = 'not a readable WAV: %s' % exc
        return result

    try:
        with handle:
            channels = handle.getnchannels()
            width = handle.getsampwidth()
            rate = handle.getframerate()
            nframes = handle.getnframes()
            result['sr'] = rate
            result['channels'] = channels
            if channels < 1:
                result['detail'] = 'invalid channel count: %d' % channels
                return result
            if width not in (1, 2, 3, 4):
                result['detail'] = 'unsupported sample width: %d bits' % (width * 8)
                return result
            if rate <= 0:
                result['detail'] = 'invalid sample rate: %d' % rate
                return result
            if nframes <= 0:
                result['detail'] = 'WAV has 0 frames'
                return result
            target = want if want < nframes else nframes
            frames_read, mins, maxs, last = _scan(
                handle, target, nframes, channels, width)
    except Exception as exc:
        result['detail'] = 'WAV read failed: %s' % exc
        return result

    if frames_read <= 0 or last <= 0:
        result['detail'] = 'WAV has 0 frames'
        return result

    result['ok'] = True
    result['buckets'] = [[_round(mins[i]), _round(maxs[i])]
                         for i in range(last)]
    result['duration'] = round(frames_read / float(rate), 6)
    detail = '%d-bit %dch @ %d Hz, %d frames, %d buckets' % (
        width * 8, channels, rate, frames_read, last)
    if frames_read != nframes:
        detail += ' (header declared %d frames)' % nframes
    result['detail'] = detail
    return result


def envelope(path, buckets: int = 1200) -> list[float] | None:
    """One absolute peak (0..1) per bucket, or None for an unreadable file.

    Same bucketing and the same single 1 MiB-chunk pass as :func:`peaks`.
    ``buckets <= 0`` raises ValueError.
    """
    data = peaks(path, buckets)
    if not data.get('ok'):
        return None
    return [max(abs(low), abs(high)) for low, high in data['buckets']]


# ---------------------------------------------------------------------------
# internals
# ---------------------------------------------------------------------------
def _check_buckets(buckets) -> int:
    try:
        want = int(buckets)
    except (TypeError, ValueError):
        raise ValueError('buckets must be a positive integer, got %r'
                         % (buckets,)) from None
    if want <= 0:
        raise ValueError('buckets must be a positive integer, got %r'
                         % (buckets,))
    return want


def _round(value: float) -> float:
    out = round(value, 3)
    return 0.0 if out == 0 else out


def _signed_array(raw: bytes, code: str, itemsize: int):
    buf = array.array(code)
    if buf.itemsize != itemsize:
        return None
    buf.frombytes(raw)
    if sys.byteorder != 'little':
        buf.byteswap()
    return buf


def _decode_mono(raw: bytes, width: int, channels: int) -> list[float]:
    """Decode one interleaved chunk to mono floats in [-1, 1]."""
    frame_bytes = width * channels
    usable = len(raw) - len(raw) % frame_bytes
    if usable <= 0:
        return []
    raw = raw[:usable]
    if width == 1:                       # unsigned, centred on 128
        mono = [(value - 128) / 128.0 for value in raw]
    elif width == 2:
        buf = _signed_array(raw, 'h', 2)
        if buf is not None:
            mono = [value / 32768.0 for value in buf]
        else:  # pragma: no cover - array('h') is 2 bytes on all targets
            mono = [value / 32768.0
                    for (value,) in struct.iter_unpack('<h', raw)]
    elif width == 3:
        mono = []
        for i in range(0, usable, 3):
            value = raw[i] | (raw[i + 1] << 8) | (raw[i + 2] << 16)
            if value & 0x800000:
                value -= 0x1000000
            mono.append(value / 8388608.0)
    else:                                # 32-bit
        buf = _signed_array(raw, 'i', 4)
        if buf is not None:
            mono = [value / 2147483648.0 for value in buf]
        else:  # pragma: no cover
            mono = [value / 2147483648.0
                    for (value,) in struct.iter_unpack('<i', raw)]
    if channels == 1 or not mono:
        return mono
    if channels == 2:
        return [(mono[i] + mono[i + 1]) * 0.5
                for i in range(0, len(mono) - 1, 2)]
    count = len(mono) // channels
    return [math.fsum(mono[i * channels:(i + 1) * channels]) / channels
            for i in range(count)]


def _scan(handle, target: int, nframes: int, channels: int, width: int):
    """One streaming pass: return (frames_read, mins, maxs, bucket_count)."""
    per_chunk = max(1, CHUNK_BYTES // (width * channels))
    mins = [0.0] * target
    maxs = [0.0] * target
    seen = bytearray(target)
    frames_read = 0
    last = 0
    while True:
        raw = handle.readframes(per_chunk)
        if not raw:
            break
        mono = _decode_mono(raw, width, channels)
        total = len(mono)
        if total == 0:
            break
        base = frames_read
        pos = 0
        while pos < total:
            bucket = ((base + pos) * target) // nframes
            if bucket >= target:
                bucket = target - 1
            end = ((bucket + 1) * nframes + target - 1) // target - base
            if end > total:
                end = total
            if end <= pos:               # defensive; cannot happen normally
                end = pos + 1
            segment = mono[pos:end]
            low, high = min(segment), max(segment)
            if not seen[bucket]:
                mins[bucket], maxs[bucket] = low, high
                seen[bucket] = 1
            else:
                if low < mins[bucket]:
                    mins[bucket] = low
                if high > maxs[bucket]:
                    maxs[bucket] = high
            if bucket + 1 > last:
                last = bucket + 1
            pos = end
        frames_read += total
    return frames_read, mins, maxs, last
