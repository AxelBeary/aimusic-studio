"""SoundFont A/B review of an unmodified MIDI source and its staged version."""
from __future__ import annotations

import io
import math
import tempfile
import threading
import wave
from itertools import groupby, zip_longest
from pathlib import Path

import mido

from . import midi, render
from .collaboration import MAX_MIDI_BYTES, PREVIEW_NOTES, PREVIEW_SECONDS

# Ten minutes of stereo PCM at 44.1 kHz / 16 bit take ~101 MiB. Leave room
# for the synth's release tail. Keep only one full render on disk at a time.
_MAX_SONG_SECONDS = 600
_MAX_WAV_BYTES = 128 * 1024 * 1024
_RENDER_LOCK = threading.Lock()


def _midi(raw: bytes) -> mido.MidiFile:
    if not isinstance(raw, bytes) or len(raw) > MAX_MIDI_BYTES:
        raise ValueError('expected MIDI bytes within the proposal size limit')
    try:
        mid = mido.MidiFile(file=io.BytesIO(raw))
    except Exception as exc:
        raise ValueError('unreadable proposal MIDI') from exc
    if mid.type not in (0, 1) or not mid.tracks or mid.ticks_per_beat <= 0:
        raise ValueError('review requires synchronous MIDI with positive ticks per beat')
    for track in mid.tracks:
        for msg in track:
            if msg.time > 0x0fffffff:
                raise ValueError('invalid MIDI delta time')
            if msg.type == 'set_tempo' and msg.tempo <= 0:
                raise ValueError('invalid MIDI tempo')
    return mid


def _events(raw: bytes):
    # Mido merges tracks and integrates the tempo map into delta seconds.
    # Include time spent on markers and other silent events, but ignore their text.
    elapsed = 0.0
    for msg in _midi(raw):
        elapsed += msg.time
        if not msg.is_meta or msg.type == 'set_tempo':
            yield round(elapsed, 6), bytes(msg.bytes())


def _changes(raw: bytes):
    # Replacing a CC lane may move its unchanged points behind other same-tick
    # events. Compare per lane, preserving duplicates and order within that lane.
    for at, events in groupby(_events(raw), key=lambda item: item[0]):
        lanes = {}
        for _, event in events:
            status = event[0] & 0xf0
            lane = event[:2] if status in (0x80, 0x90, 0xa0, 0xb0) else event[:1]
            lanes.setdefault(lane, []).append(event)
        yield at, lanes


def suggest_start(before: bytes, after: bytes) -> float:
    """Lead into the earliest changed, inserted or removed event by one second."""
    for old, new in zip_longest(_changes(before), _changes(after)):
        if old != new:
            first = min(item[0] for item in (old, new) if item is not None)
            return max(0.0, first - 1.0)
    return 0.0


def melody_excerpt(source: bytes, start: float) -> list:
    """Return one shared sketch for controller-only or instrument-only edits.

    Skip leading silence and keep sustained notes crossing the suggested start.
    Relative note times are seconds, matching the browser's simple oscillator.
    """
    doc = midi.document(_midi(source))
    notes = sorted(n[:4] for track in doc['tracks'] for n in track['notes'])
    first = next((t for t, d, _, _ in notes if t + d > start), None)
    if first is None:
        return []
    start = max(first, start)
    end = start + PREVIEW_SECONDS
    return [[max(0, t - start), min(t+d, end) - max(start, t), pitch, velocity]
            for t, d, pitch, velocity in notes if t < end and t+d > start][:PREVIEW_NOTES]


def _excerpt(path: Path, start: float, seconds: float) -> tuple[bytes, bool]:
    if path.stat().st_size > _MAX_WAV_BYTES:
        raise RuntimeError('review WAV exceeds the temporary file limit')
    with wave.open(str(path), 'rb') as source:
        channels, width, rate, frames, *_ = source.getparams()
        if channels not in (1, 2) or width != 2 or not 0 < rate <= 44100 or not frames:
            raise RuntimeError('expected nonempty mono or stereo 16-bit PCM from FluidSynth')
        offset = frames if start >= frames / rate else int(start * rate)
        count = round(seconds * rate)
        available = min(count, frames - offset)
        source.setpos(offset)
        pcm = source.readframes(available)
        if len(pcm) != available * channels * width:
            raise RuntimeError('truncated review WAV')

    result = io.BytesIO()
    with wave.open(result, 'wb') as out:
        out.setnchannels(channels)
        out.setsampwidth(width)
        out.setframerate(rate)
        out.writeframes(pcm.ljust(count * channels * width, b'\x00'))
    return result.getvalue(), available > 0


def _render_one(raw, fluidsynth, soundfont, start, seconds):
    # Render from the very beginning to retain programs, pedals, sustained
    # notes and release tails across the cut. Never rewrite the source MIDI.
    try:
        with tempfile.TemporaryDirectory(prefix='studio-review-') as directory:
            midi = Path(directory) / 'source.mid'
            wav = midi.with_suffix('.wav')
            midi.write_bytes(raw)
            ok, _, detail = render.render(midi, wav, soundfont, fluidsynth, timeout=60)
            if not ok:
                raise RuntimeError(f'review render failed: {detail}')
            return _excerpt(wav, start, seconds)
    except (OSError, wave.Error, EOFError, ValueError, TypeError, OverflowError) as exc:
        raise RuntimeError(f'cannot render or read review audio: {exc}') from exc


def render_pair(before: bytes, after: bytes, fluidsynth, soundfont, *,
                start: float, seconds: float) -> tuple[bytes, bytes]:
    """Return independent WAVs with equal playback duration, padding short sides."""
    if type(start) not in (int, float) or not 0 <= start < math.inf:
        raise ValueError('start must be a finite non-negative number of seconds')
    if type(seconds) not in (int, float) or not 2 <= seconds <= 30:
        raise ValueError('review duration must be between 2 and 30 seconds')
    with _RENDER_LOCK:
        for raw in (before, after):
            if round(_midi(raw).length, 6) > _MAX_SONG_SECONDS:
                raise ValueError(f'review supports songs up to {_MAX_SONG_SECONDS} seconds')
        a, has_a = _render_one(before, fluidsynth, soundfont, start, seconds)
        b, has_b = _render_one(after, fluidsynth, soundfont, start, seconds)
        if not (has_a or has_b):
            raise ValueError('start is past both rendered versions')
        return a, b
