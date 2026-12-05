# -*- coding: utf-8 -*-
"""Time-base alignment between a MIDI file and its rendered audio.

A render never has exactly the MIDI duration: a reverb tail adds seconds at the
end, a count-in may add silence at the start. The browser follows the audio
playhead but draws the piano roll from MIDI, so every piece needs one number:

    audio_time = midi_time + offset      (offset in seconds, may be negative)

This module estimates that number: it parses the MIDI onsets (the tempo map is
resolved here), decodes the WAV with the stdlib, turns both into onset
envelopes and cross-correlates them.

Deliberately standalone: the sibling midi/edit modules are never imported here,
because that would create an import cycle once they start consuming offsets.
numpy is optional;
without it the fallback runs at a coarser hop and says so in
estimate_offset()["method"].

Only .wav audio is supported (stdlib wave); .mp3/.flac/.ogg/.m4a need a decoder
that is not installed, so audio_mono() returns None for them instead of
guessing.
"""
from __future__ import annotations

import bisect
import json
import math
import os
import struct
import sys
from array import array
from itertools import islice
from pathlib import Path

try:  # mido is a declared dependency of the studio package
    import mido
except Exception:  # pragma: no cover - only on a broken install
    mido = None  # type: ignore[assignment]

try:  # always present on CPython, but keep the module import-safe
    import wave as _wave
except Exception:  # pragma: no cover
    _wave = None

try:  # optional: only makes the correlation faster
    import numpy as _np
except Exception:  # pragma: no cover - tests exercise the fallback directly
    _np = None

__all__ = [
    'available', 'midi_onsets', 'audio_mono', 'onset_envelope',
    'estimate_offset', 'save_offsets', 'load_offsets',
]

_WAV_SUFFIXES = ('.wav', '.wave')
_DEFAULT_TEMPO = 500000      # MIDI default: 120 bpm
_PURE_HOP = 0.05             # hop used when numpy is unavailable
_SMOOTH_SEC = 0.02           # short-window smoothing width for envelopes
_PURE_MAX_HOPS = 20000.0     # decimate audio longer than this many hops
_MIN_RMS = 1e-6
_PERMILLE = 1000.0


# --------------------------------------------------------------------------
# capabilities
# --------------------------------------------------------------------------
def _numpy():
    """Return the numpy module when usable, else None."""
    return _np


def available() -> dict:
    """Report which optional pieces of the pipeline are usable here.

    Keys: 'numpy' (bool, fast FFT correlation) and 'audio' ('wave' when the
    stdlib decoder is present, else 'none').
    """
    return {
        'numpy': _numpy() is not None,
        'audio': 'wave' if _wave is not None else 'none',
    }


# --------------------------------------------------------------------------
# MIDI onsets (own tempo map -- no dependency on the sibling midi module)
# --------------------------------------------------------------------------
def _merged_tempos(mid) -> list[tuple[int, int]]:
    """Merge set_tempo from every track into ascending [(tick, us), ...]."""
    points: list[tuple[int, int]] = []
    for track in mid.tracks:
        tick = 0
        for msg in track:
            tick += msg.time
            if msg.type == 'set_tempo':
                points.append((int(tick), int(msg.tempo)))
    points.sort()
    merged: list[tuple[int, int]] = []
    for tick, tempo in points:
        if merged and merged[-1][0] == tick:
            merged[-1] = (tick, tempo)      # same tick: last one wins
        else:
            merged.append((tick, tempo))
    if not merged or merged[0][0] > 0:
        merged.insert(0, (0, _DEFAULT_TEMPO))
    return merged


def _seconds_fn(tempos: list[tuple[int, int]], tpb: int):
    """Build tick -> seconds by integrating the tempo map piecewise."""
    ticks = [tick for tick, _ in tempos]
    starts = [0.0]
    for i in range(1, len(tempos)):
        span = tempos[i][0] - tempos[i - 1][0]
        starts.append(starts[-1] + mido.tick2second(span, tpb, tempos[i - 1][1]))

    def to_seconds(tick: float) -> float:
        i = bisect.bisect_right(ticks, tick) - 1
        if i < 0:
            i = 0
        return starts[i] + mido.tick2second(tick - ticks[i], tpb, tempos[i][1])

    return to_seconds


def midi_onsets(midi_path, hop: float = 0.01, tpb: int | None = None):
    """Return (sorted note_on times in seconds, total duration in seconds).

    Every note_on with velocity > 0 is one onset; simultaneous notes (a chord)
    keep all their entries. Tempo changes on any track are merged and
    integrated, so a file that changes tempo mid-way is timed exactly.

    hop is accepted for call-site symmetry and ignored: onset times are never
    quantised, so callers get the exact value. tpb overrides the file's
    ticks_per_beat when it is known to be wrong.

    Raises FileNotFoundError for a missing path and ValueError for bytes mido
    cannot parse (this module does not hide those two cases).
    """
    if mido is None:  # pragma: no cover - broken install only
        raise RuntimeError('需要 mido 才能解析 MIDI')
    path = Path(midi_path)
    try:
        mid = mido.MidiFile(str(path))
    except FileNotFoundError:
        raise
    except Exception as exc:
        raise ValueError(f'无法解析 MIDI 文件：{path}（{exc}）') from exc

    beat = mid.ticks_per_beat if tpb is None else int(tpb)
    if beat <= 0:
        raise ValueError(f'非法 ticks_per_beat：{beat}')
    to_seconds = _seconds_fn(_merged_tempos(mid), beat)

    onsets: list[float] = []
    end_tick = 0
    for track in mid.tracks:
        tick = 0
        for msg in track:
            tick += msg.time
            if msg.type == 'note_on' and msg.velocity > 0:
                onsets.append(to_seconds(tick))
        if tick > end_tick:
            end_tick = tick
    onsets.sort()
    return onsets, float(to_seconds(end_tick))


# --------------------------------------------------------------------------
# WAV decoding
# --------------------------------------------------------------------------
def _pcm_numpy(raw: bytes, width: int, channels: int):
    """Decode interleaved PCM bytes to a mono float64 numpy array."""
    np = _numpy()
    usable = (len(raw) // max(1, width * channels)) * (width * channels)
    raw = raw[:usable]
    if width == 1:
        data = np.frombuffer(raw, dtype=np.uint8).astype(np.float64) - 128.0
        data /= 128.0
    elif width == 2:
        data = np.frombuffer(raw, dtype='<i2').astype(np.float64) / 32768.0
    elif width == 3:
        triplets = np.frombuffer(raw, dtype=np.uint8)
        triplets = triplets[: (triplets.size // 3) * 3].reshape(-1, 3).astype(np.int32)
        merged = triplets[:, 0] | (triplets[:, 1] << 8) | (triplets[:, 2] << 16)
        merged = np.where(merged >= 0x800000, merged - 0x1000000, merged)
        data = merged.astype(np.float64) / 8388608.0
    else:  # 32-bit
        data = np.frombuffer(raw, dtype='<i4').astype(np.float64) / 2147483648.0
    if channels > 1:
        data = data[: (data.size // channels) * channels]
        data = data.reshape(-1, channels).mean(axis=1)
    return data


def _signed_ints(raw: bytes, width: int):
    """Little-endian signed PCM bytes -> sequence of ints (pure-Python path)."""
    code = 'h' if width == 2 else 'i'
    buf = array(code)
    if buf.itemsize == width:
        buf.frombytes(raw)
        if sys.byteorder != 'little':
            buf.byteswap()
        return buf
    fmt = '<h' if width == 2 else '<i'
    return [item[0] for item in struct.iter_unpack(fmt, raw)]


def _pcm_python(raw: bytes, width: int, channels: int) -> list[float]:
    """Decode interleaved PCM bytes to a mono list of floats (no numpy)."""
    usable = (len(raw) // max(1, width * channels)) * (width * channels)
    raw = raw[:usable]
    if width == 1:
        values = [(byte - 128) / 128.0 for byte in raw]
    elif width == 2:
        values = [sample / 32768.0 for sample in _signed_ints(raw, 2)]
    elif width == 3:
        values = []
        for i in range(0, len(raw), 3):
            value = raw[i] | (raw[i + 1] << 8) | (raw[i + 2] << 16)
            if value & 0x800000:
                value -= 0x1000000
            values.append(value / 8388608.0)
    else:  # 32-bit
        values = [sample / 2147483648.0 for sample in _signed_ints(raw, 4)]
    if channels > 1:
        count = len(values) // channels
        values = [math.fsum(values[i * channels:(i + 1) * channels]) / channels
                  for i in range(count)]
    return values


def _block_mean(values: list[float], factor: int) -> list[float]:
    """Average consecutive blocks of factor samples (cheap decimation)."""
    out: list[float] = []
    stream = iter(values)
    while True:
        chunk = list(islice(stream, factor))
        if len(chunk) < factor:
            return out
        out.append(math.fsum(chunk) / factor)


def audio_mono(audio_path, hop: float = 0.01):
    """Decode .wav into (mono samples, sample rate) or None.

    numpy available -> numpy.float64 array; otherwise list[float].
    8/16/24/32-bit PCM is scaled to [-1, 1); every channel is averaged into
    one. Other containers (mp3/flac/ogg/m4a) return None -- decoding them would
    need a third-party stack this project does not ship.

    Raises FileNotFoundError for a missing path and ValueError for a .wav the
    stdlib cannot read. hop only matters on the numpy-less path: audio longer
    than _PURE_MAX_HOPS analysis frames is decimated to keep the pure-Python
    envelope pass bounded (the returned rate shrinks).
    """
    if _wave is None:  # pragma: no cover - CPython always has wave
        return None
    path = Path(audio_path)
    if path.suffix.lower() not in _WAV_SUFFIXES:
        return None
    try:
        with _wave.open(str(path), 'rb') as handle:
            channels = handle.getnchannels()
            width = handle.getsampwidth()
            rate = handle.getframerate()
            frames = handle.getnframes()
            raw = handle.readframes(frames)
    except FileNotFoundError:
        raise
    except Exception as exc:
        raise ValueError(f'无法读取 WAV：{path}（{exc}）') from exc

    if channels < 1:
        raise ValueError(f'WAV 声道数非法：{channels}（{path}）')
    if width not in (1, 2, 3, 4):
        raise ValueError(f'不支持的 WAV 位宽：{width * 8} 位（{path}）')
    if rate <= 0:
        raise ValueError(f'WAV 采样率非法：{rate}（{path}）')

    if _numpy() is not None:
        return _pcm_numpy(raw, width, channels), float(rate)

    mono = _pcm_python(raw, width, channels)
    limit = _PURE_MAX_HOPS / max(float(hop), 1e-3)
    if len(mono) > limit:
        factor = max(2, int(math.ceil(len(mono) / limit)))
        mono = _block_mean(mono, factor)
        rate = rate / factor
    return mono, float(rate)


# --------------------------------------------------------------------------
# Envelopes
# --------------------------------------------------------------------------
def _triangular_kernel(radius: int) -> list[float]:
    """Normalised triangular kernel of half-width radius."""
    radius = max(1, int(radius))
    weights = [radius + 1 - abs(i) for i in range(-radius, radius + 1)]
    total = float(sum(weights))
    return [weight / total for weight in weights]


def _diff_positive(values):
    """First difference, half-wave rectified (energy can only rise)."""
    np = _numpy()
    if np is not None:
        return np.maximum(np.diff(values, prepend=0.0), 0.0)
    if not values:
        return []
    return [values[0]] + [max(0.0, values[i] - values[i - 1])
                          for i in range(1, len(values))]


def _smooth(values, kernel: list[float]):
    """Centred convolution with a short kernel, zero padded at both ends."""
    np = _numpy()
    if np is not None:
        data = np.asarray(values, dtype=float)
        if data.size == 0:
            return data
        if data.size < len(kernel):
            padded = np.zeros(len(kernel), dtype=float)
            padded[:data.size] = data
            return np.convolve(padded, kernel, mode='same')[:data.size]
        return np.convolve(data, kernel, mode='same')
    total = len(values)
    if total == 0:
        return []
    radius = len(kernel) // 2
    out = []
    for i in range(total):
        acc = 0.0
        for j, weight in enumerate(kernel):
            source = i + j - radius
            if 0 <= source < total:
                acc += weight * values[source]
        out.append(acc)
    return out


def _max_value(values) -> float:
    """Largest element (0.0 for empty input), numpy or list."""
    np = _numpy()
    if np is not None and isinstance(values, np.ndarray):
        return float(values.max()) if values.size else 0.0
    return float(max(values)) if values else 0.0


def _energy(values) -> float:
    """Sum of squares (numpy or list)."""
    np = _numpy()
    if np is not None and isinstance(values, np.ndarray):
        return float(np.dot(values, values))
    return math.fsum(float(v) * float(v) for v in values)


def _rms(samples) -> float:
    """Root mean square level of the mono signal."""
    np = _numpy()
    if np is not None:
        data = np.asarray(samples, dtype=float)
        return float(np.sqrt(np.mean(data * data))) if data.size else 0.0
    if not samples:
        return 0.0
    return math.sqrt(math.fsum(float(v) * float(v) for v in samples) / len(samples))


def onset_envelope(samples, sr, hop: float = 0.01):
    """Energy-flux onset envelope on a fixed hop grid, max-normalised to 1.

    Each frame's energy is half-wave differentiated (only rises count), then
    smoothed with a short triangular window. Returns a numpy array when numpy
    is available, otherwise list[float]. All-zero input stays all zero.
    """
    sr = float(sr)
    hop = float(hop)
    if not math.isfinite(sr) or sr <= 0:
        raise ValueError(f'非法采样率：{sr}')
    if not math.isfinite(hop) or hop <= 0:
        raise ValueError(f'非法 hop：{hop}')

    np = _numpy()
    frame = max(1, int(round(hop * sr)))
    if np is not None:
        data = np.asarray(samples, dtype=float).ravel()
        if data.size == 0:
            return np.zeros(0, dtype=float)
        blocks = data.size // frame
        if blocks:
            energy = np.square(data[:blocks * frame].reshape(blocks, frame)).sum(axis=1)
        else:
            energy = np.asarray([float(np.dot(data, data))])
    else:
        data = [float(v) for v in samples]
        if not data:
            return []
        energy = [math.fsum(v * v for v in data[start:start + frame])
                  for start in range(0, len(data) - frame + 1, frame)]
        if not energy:
            energy = [math.fsum(v * v for v in data)]

    flux = _diff_positive(energy)
    kernel = _triangular_kernel(max(1, int(round(_SMOOTH_SEC / hop))))
    env = _smooth(flux, kernel)
    peak = _max_value(env)
    if peak > 0:
        if np is not None:
            env = env / peak
        else:
            env = [value / peak for value in env]
    return env


def _onset_train(onsets, duration: float, hop: float):
    """MIDI onsets as an envelope-like impulse train on the same hop grid."""
    length = max(1, int(math.ceil(max(duration, 0.0) / hop)) + 3)
    np = _numpy()
    train = np.zeros(length, dtype=float) if np is not None else [0.0] * length
    for when in onsets:
        position = when / hop
        low = int(math.floor(position))
        frac = position - low
        if 0 <= low < length:
            train[low] += 1.0 - frac
        if 0 <= low + 1 < length:
            train[low + 1] += frac
    kernel = _triangular_kernel(max(1, int(round(_SMOOTH_SEC / hop))))
    smoothed = _smooth(train, kernel)
    peak = _max_value(smoothed)
    if peak > 0:
        if np is not None:
            smoothed = smoothed / peak
        else:
            smoothed = [value / peak for value in smoothed]
    return smoothed


# --------------------------------------------------------------------------
# Correlation
# --------------------------------------------------------------------------
def _xcorr_scores(a, b, lags: list[int]):
    """score[s] = sum_n a[n] * b[n - s] for every s in lags."""
    np = _numpy()
    if np is not None:
        spread = max(abs(lags[0]), abs(lags[-1]))
        size = len(a) + len(b) + 2 * spread + 4
        nfft = 1 << (size - 1).bit_length()
        spec_a = np.fft.rfft(np.asarray(a, dtype=float), nfft)
        spec_b = np.fft.rfft(np.asarray(b, dtype=float), nfft)
        circular = np.fft.irfft(spec_a * np.conj(spec_b), nfft)
        index = np.asarray([s if s >= 0 else nfft + s for s in lags], dtype=np.int64)
        return circular[index]

    na, nb = len(a), len(b)
    scores = []
    for shift in lags:
        start = shift if shift > 0 else 0
        stop = min(na, nb + shift)          # index k - shift must stay < nb
        if stop <= start:
            scores.append(0.0)
        else:
            scores.append(math.fsum(a[k] * b[k - shift]
                                    for k in range(start, stop)))
    return scores


def _argmax(values) -> int:
    np = _numpy()
    if np is not None and isinstance(values, np.ndarray):
        return int(np.argmax(values))
    return max(range(len(values)), key=lambda i: values[i])


def _clamp01(value: float) -> float:
    return 0.0 if value < 0.0 else 1.0 if value > 1.0 else value


def estimate_offset(midi_path, audio_path, *, max_lag: float = 8.0,
                    hop: float = 0.01) -> dict:
    """Estimate the offset that maps MIDI time onto audio time.

    Returns {"ok", "offset", "confidence", "method", "detail",
    "audio_duration", "midi_duration"} where audio_time = midi_time + offset
    (positive: the audio runs late). confidence is in 0..1 and comes from the
    correlation peak against the best competing peak.

    Never raises for bad input: an unreadable/broken MIDI, an unsupported or
    silent audio file, or a MIDI without note_on all come back as ok=False
    with a human-readable detail.
    """
    result = {
        'ok': False,
        'offset': 0.0,
        'confidence': 0.0,
        'method': 'none',
        'detail': '',
        'audio_duration': 0.0,
        'midi_duration': 0.0,
    }
    if max_lag <= 0 or not math.isfinite(max_lag):
        raise ValueError(f'非法 max_lag：{max_lag}')

    np = _numpy()
    hop_audio = float(hop) if np is not None else max(float(hop), _PURE_HOP)

    try:
        onsets, midi_duration = midi_onsets(midi_path, hop=hop)
    except Exception as exc:
        result['detail'] = f'无法读取 MIDI：{exc}'
        return result
    result['midi_duration'] = float(midi_duration)

    try:
        loaded = audio_mono(audio_path, hop=hop)
    except Exception as exc:
        result['detail'] = f'无法读取音频：{exc}'
        return result
    if loaded is None:
        result['detail'] = f'不支持的音频格式（只支持 .wav）：{audio_path}'
        return result

    samples, sr = loaded
    if sr <= 0 or len(samples) == 0:
        result['detail'] = '音频为空（0 帧），无法估计偏移'
        return result
    result['audio_duration'] = float(len(samples) / sr)

    if not onsets:
        result['detail'] = 'MIDI 里没有 note_on，无法估计偏移'
        return result
    if _rms(samples) < _MIN_RMS:
        result['detail'] = '音频是静音（RMS ≈ 0），无法估计偏移'
        return result

    env = onset_envelope(samples, sr, hop=hop_audio)
    if _max_value(env) <= 0.0:
        result['detail'] = '音频没有能量变化（恒定电平或纯静音），无法估计偏移'
        return result

    train = _onset_train(onsets, midi_duration, hop_audio)
    frames = max(1, int(round(float(max_lag) / hop_audio)))
    lags = list(range(-frames, frames + 1))
    scores = _xcorr_scores(env, train, lags)

    best = _argmax(scores)
    peak = float(scores[best])
    denom = math.sqrt(max(_energy(env) * _energy(train), 0.0))
    norm_peak = peak / denom if denom > 0 else 0.0
    if norm_peak <= 1e-12:
        result['detail'] = '互相关没有峰值（MIDI 与音频完全对不上）'
        return result

    # Parabolic refinement gives sub-hop precision around the discrete peak.
    frac = 0.0
    if 0 < best < len(lags) - 1:
        left, centre, right = (float(scores[best - 1]), peak,
                               float(scores[best + 1]))
        curvature = left - 2.0 * centre + right
        if abs(curvature) > 1e-15:
            candidate = 0.5 * (left - right) / curvature
            if -1.0 <= candidate <= 1.0:
                frac = candidate
    offset = (lags[best] + frac) * hop_audio

    # Confidence: the peak must clearly beat the best lag outside a guard band.
    guard = max(2, int(round(0.15 / hop_audio)))
    secondary = 0.0
    competitors = 0
    for index, _lag in enumerate(lags):
        if abs(index - best) <= guard:
            continue
        competitors += 1
        value = float(scores[index])
        if value > secondary:
            secondary = value
    if not competitors:
        secondary = 0.0
    ratio = peak / max(secondary, 1e-12)
    strength = _clamp01(norm_peak / 0.25)
    confidence = _clamp01((ratio - 1.0) / 3.0) * strength

    method = (f'xcorr-fft@{hop_audio:.3f}s' if np is not None
              else f'xcorr-direct@{hop_audio:.3f}s-no-numpy')
    railed = best == 0 or best == len(lags) - 1
    detail = (
        f'帧 lag {lags[best]:+d}（{hop_audio * _PERMILLE:.0f} ms/帧），'
        f'峰值/次峰 = {ratio:.2f}，归一化峰值 {norm_peak:.3f}；'
        f'音频比 MIDI 长 {result["audio_duration"] - midi_duration:+.3f}s'
    )
    if railed:
        detail += '；警告：峰值贴到 max_lag 边界，可能需要加大 max_lag'
    if np is None:
        detail += '；无 numpy，hop 已放大到 0.05s，精度较低'

    result.update({
        'ok': True,
        'offset': round(offset, 4),
        'confidence': round(confidence, 3),
        'method': method,
        'detail': detail,
    })
    return result


# --------------------------------------------------------------------------
# Persistence
# --------------------------------------------------------------------------
def _offsets_path(data_dir) -> Path:
    return Path(data_dir) / 'offsets.json'


def save_offsets(data_dir, mapping: dict) -> dict:
    """Write {piece_id: offset_seconds} to <data_dir>/offsets.json.

    Values are coerced to finite floats; anything else is dropped. The file is
    UTF-8, LF-only, sorted, and replaced atomically so a reader never sees a
    half-written file. Returns the mapping that was actually written.
    """
    cleaned: dict[str, object] = {}
    for key, value in dict(mapping or {}).items():
        if isinstance(value, dict):
            # a richer record (offset + confidence + method) is kept as JSON
            record = {}
            for k in ('offset', 'confidence', 'method', 'detail', 'audio',
                      'at', 'audio_duration', 'midi_duration'):
                if k in value:
                    item = value[k]
                    if isinstance(item, (int, float)) and not math.isfinite(float(item)):
                        continue
                    record[k] = item
            try:
                number = float(record.get('offset'))
            except (TypeError, ValueError):
                continue
            if math.isfinite(number):
                record['offset'] = number
                cleaned[str(key)] = record
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number):
            cleaned[str(key)] = number

    target = _offsets_path(data_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(cleaned, ensure_ascii=False, indent=2,
                         sort_keys=True) + '\n'
    temporary = target.with_suffix('.json.tmp')
    with open(temporary, 'w', encoding='utf-8', newline='\n') as handle:
        handle.write(payload)
    os.replace(temporary, target)
    return cleaned


def load_offsets(data_dir) -> dict:
    """Read <data_dir>/offsets.json; any problem returns {}.

    A missing file, invalid JSON, a non-object document or non-numeric values
    are all tolerated -- a corrupt offsets file must never break playback.
    """
    target = _offsets_path(data_dir)
    try:
        raw = target.read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        return {}
    if raw.startswith('\ufeff'):
        raw = raw[1:]
    try:
        document = json.loads(raw)
    except ValueError:
        return {}
    if not isinstance(document, dict):
        return {}
    offsets: dict[str, object] = {}
    for key, value in document.items():
        if not isinstance(key, str) or isinstance(value, bool):
            continue
        if isinstance(value, dict):
            try:
                number = float(value.get('offset'))
            except (TypeError, ValueError):
                continue
            if math.isfinite(number):
                record = dict(value)
                record['offset'] = number
                offsets[key] = record
            continue
        if not isinstance(value, (int, float)):
            continue
        number = float(value)
        if math.isfinite(number):
            offsets[key] = number
    return offsets
