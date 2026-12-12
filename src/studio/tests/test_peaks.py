# -*- coding: utf-8 -*-
"""Tests for studio.peaks: browser waveform buckets from standard-library WAVs."""
import json
import math
import struct
import sys
import wave
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from studio import peaks as peaksmod  # noqa: E402

RATE = 8000


def _write_wav(path, channels, width, rate, payload):
    with wave.open(str(path), 'wb') as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(width)
        handle.setframerate(rate)
        handle.writeframes(payload)
    return path


def _sine16(path, seconds=1.0, rate=RATE, freq=440.0, amp=0.5, channels=1):
    total = int(round(seconds * rate))
    def sample(i):
        return int(round(amp * 32767 * math.sin(2 * math.pi * freq * i / rate)))
    if channels == 1:
        payload = b''.join(struct.pack('<h', sample(i)) for i in range(total))
    else:
        payload = b''.join(struct.pack('<h', sample(i)) * channels
                           for i in range(total))
    return _write_wav(path, channels, 2, rate, payload)


def test_one_second_sine_1200_buckets(tmp_path):
    path = _sine16(tmp_path / 'sine.wav')
    data = peaksmod.peaks(path, 1200)
    assert data['ok'] is True, data['detail']
    assert data['sr'] == RATE
    assert data['channels'] == 1
    assert data['duration'] == pytest.approx(1.0, abs=1e-6)
    assert len(data['buckets']) == 1200
    for low, high in data['buckets']:
        assert -1.0 <= low <= high <= 1.0
        assert round(low, 3) == low and round(high, 3) == high
    assert max(high for _, high in data['buckets']) > 0.45
    assert min(low for low, _ in data['buckets']) < -0.45
    json.dumps(data)                     # must be browser-transferable JSON


def test_bucket_count_caps_at_frame_count(tmp_path):
    path = _sine16(tmp_path / 'sine.wav')

    data = peaksmod.peaks(path, 32)
    assert data['ok'] is True, data['detail']
    assert len(data['buckets']) == 32

    ten = _write_wav(tmp_path / 'ten.wav', 1, 2, RATE,
                     b''.join(struct.pack('<h', v) for v in range(10)))
    data = peaksmod.peaks(ten, 1000)
    assert data['ok'] is True, data['detail']
    assert len(data['buckets']) == 10
    assert data['duration'] == pytest.approx(10 / RATE, abs=1e-9)

    data = peaksmod.peaks(ten, 1)
    assert len(data['buckets']) == 1


def test_stereo_is_averaged_to_mono(tmp_path):
    payload = b''.join(struct.pack('<hh', 16384, 3277) for _ in range(200))
    path = _write_wav(tmp_path / 'stereo.wav', 2, 2, RATE, payload)
    data = peaksmod.peaks(path, 20)
    assert data['ok'] is True, data['detail']
    assert data['channels'] == 2
    assert len(data['buckets']) == 20
    peak = max(max(abs(low), abs(high)) for low, high in data['buckets'])
    assert peak == pytest.approx((16384 + 3277) / 2 / 32768, abs=0.001)


def test_eight_bit_unsigned_is_offset_by_128(tmp_path):
    path = _write_wav(tmp_path / 'eight.wav', 1, 1, RATE,
                      bytes([255, 0, 128]))
    data = peaksmod.peaks(path, 3)
    assert data['ok'] is True, data['detail']
    assert data['buckets'] == [[0.992, 0.992], [-1.0, -1.0], [0.0, 0.0]]


def test_24_and_32_bit_signed_scaling(tmp_path):
    mono24 = _write_wav(tmp_path / 'm24.wav', 1, 3, RATE,
                        b''.join(struct.pack('<i', v)[:3]
                                 for v in (0x400000, -0x400000, 0)))
    data = peaksmod.peaks(mono24, 3)
    assert data['ok'] is True, data['detail']
    assert data['buckets'] == [[0.5, 0.5], [-0.5, -0.5], [0.0, 0.0]]

    mono32 = _write_wav(tmp_path / 'm32.wav', 1, 4, RATE,
                        b''.join(struct.pack('<i', v)
                                 for v in (0x40000000, -0x40000000, 0)))
    data = peaksmod.peaks(mono32, 3)
    assert data['ok'] is True, data['detail']
    assert data['buckets'] == [[0.5, 0.5], [-0.5, -0.5], [0.0, 0.0]]


def test_silence_and_multi_chunk_file_stay_near_zero(tmp_path):
    path = _write_wav(tmp_path / 'silence.wav', 1, 2, RATE, bytes(800 * 2))
    data = peaksmod.peaks(path, 10)
    assert data['ok'] is True, data['detail']
    assert len(data['buckets']) == 10
    for low, high in data['buckets']:
        assert abs(low) <= 0.001 and abs(high) <= 0.001

    # >1 MiB of PCM forces more than one readframes() chunk.
    long_path = _write_wav(tmp_path / 'long-silence.wav', 1, 2, RATE,
                           bytes(600000 * 2))
    data = peaksmod.peaks(long_path, 1200)
    assert data['ok'] is True, data['detail']
    assert len(data['buckets']) == 1200
    assert all(low == 0.0 and high == 0.0 for low, high in data['buckets'])


def test_bad_inputs_return_ok_false(tmp_path):
    missing = peaksmod.peaks(tmp_path / 'nope.wav')
    assert missing['ok'] is False
    assert 'not found' in missing['detail'].lower()

    corrupt = tmp_path / 'corrupt.wav'
    corrupt.write_bytes(b'this is not a riff/wave file')
    broken = peaksmod.peaks(corrupt)
    assert broken['ok'] is False
    assert broken['detail']

    empty = tmp_path / 'empty.wav'
    empty.write_bytes(b'')
    assert peaksmod.peaks(empty)['ok'] is False

    zero = _write_wav(tmp_path / 'zero.wav', 1, 2, RATE, b'')
    zero_frames = peaksmod.peaks(zero)
    assert zero_frames['ok'] is False
    assert '0 frames' in zero_frames['detail']

    text = tmp_path / 'not-audio.txt'
    text.write_text('nope', encoding='utf-8')
    assert peaksmod.peaks(text)['ok'] is False


def test_envelope_length_and_range(tmp_path):
    path = _sine16(tmp_path / 'sine.wav', seconds=0.1, amp=0.5)
    env = peaksmod.envelope(path, 50)
    assert isinstance(env, list) and len(env) == 50
    assert all(0.0 <= value <= 1.0 for value in env)
    assert max(env) > 0.45
    assert peaksmod.envelope(tmp_path / 'nope.wav', 50) is None


def test_invalid_bucket_counts_raise(tmp_path):
    path = _sine16(tmp_path / 'sine.wav', seconds=0.01)
    for bad in (0, -1, -1200):
        with pytest.raises(ValueError):
            peaksmod.peaks(path, bad)
        with pytest.raises(ValueError):
            peaksmod.envelope(path, bad)


def test_available_contract():
    assert peaksmod.available() == {'wave': True, 'formats': ['.wav']}
