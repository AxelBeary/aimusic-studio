"""Optional fast preview: MIDI -> WAV via FluidSynth.

This is a *preview*, not a master. It does not stem-render, mix, EQ, or limit,
so loudness will differ from a real production pipeline. Its job is to answer
"is this the right direction?" in seconds instead of minutes.

If FluidSynth or a soundfont is missing, every caller gets a clear error and the
editor keeps working — preview is never required.
"""
from __future__ import annotations

import shutil
import subprocess
import time
import wave
from pathlib import Path

import mido


def available(fluidsynth, soundfont) -> bool:
    return bool(fluidsynth) and bool(soundfont) \
        and Path(fluidsynth).exists() and Path(soundfont).exists()


def render(midi, wav, soundfont, fluidsynth=None, *,
           sr: int = 44100, gain: float = 0.6, timeout: int = 600):
    """Return (ok, seconds, message). Never raises for expected failures."""
    midi, wav = Path(midi), Path(wav)
    fs = fluidsynth or shutil.which('fluidsynth')
    if not fs or not Path(fs).exists():
        return False, 0.0, 'FluidSynth not found. Set AIMUSIC_FLUIDSYNTH or install it.'
    if not soundfont or not Path(soundfont).exists():
        return False, 0.0, 'SoundFont not found. Set AIMUSIC_SOUNDFONT to a .sf2 file.'
    if not midi.exists():
        return False, 0.0, f'MIDI not found: {midi}'

    wav.parent.mkdir(parents=True, exist_ok=True)
    cmd = [str(fs), '-ni', '-g', str(gain), '-F', str(wav),
           '-r', str(sr), str(soundfont), str(midi)]
    t0 = time.time()
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, time.time() - t0, f'render timed out after {timeout}s'
    dt = time.time() - t0
    if p.returncode != 0 or not wav.exists():
        tail = (p.stderr or p.stdout or '').strip()[-400:]
        return False, dt, f'fluidsynth exit {p.returncode}: {tail}'
    return True, dt, f'{wav.stat().st_size} bytes'


def filter_tracks(src, dst, mute=(), solo=None) -> tuple[bool, str]:
    """Write a copy where muted tracks keep their meta events but lose their notes.

    Deleting whole tracks would drop the tempo map (it usually lives on its own
    track), so muted tracks are *emptied of notes* instead. Returns (ok, message).
    """
    src, dst = Path(src), Path(dst)
    try:
        mid = mido.MidiFile(str(src))
    except (OSError, ValueError) as e:
        return False, f'unreadable midi: {e}'
    blocked = {int(x) for x in (mute or [])}
    if solo:
        allowed = {int(x) for x in solo}
        blocked |= {i for i in range(len(mid.tracks)) if i not in allowed}
    for i, tr in enumerate(mid.tracks):
        if i not in blocked:
            continue
        new = mido.MidiTrack()
        for msg in tr:
            if msg.is_meta:
                new.append(msg.copy())
        mid.tracks[i] = new
    dst.parent.mkdir(parents=True, exist_ok=True)
    mid.save(str(dst))
    return True, f'{dst.stat().st_size} bytes'


def trim_wav(src, dst, start_sec: float, end_sec: float) -> tuple[bool, str]:
    """Copy [start, end) of a WAV to a new file. Returns (ok, message).

    Loop preview needs only a few seconds of audio; slicing the already-rendered
    WAV is far cheaper than asking the synth to re-render a sub-range.
    """
    src, dst = Path(src), Path(dst)
    if end_sec <= start_sec:
        return False, 'end must be after start'
    try:
        with wave.open(str(src), 'rb') as r:
            sr = r.getframerate()
            a = max(0, int(start_sec * sr))
            b = min(r.getnframes(), int(end_sec * sr))
            r.setpos(a)
            frames = r.readframes(max(0, b - a))
            params = r.getparams()
    except (wave.Error, OSError) as e:
        return False, f'unreadable wav: {e}'
    if not frames:
        return False, 'empty range'
    dst.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(dst), 'wb') as w:
        w.setnchannels(params.nchannels)
        w.setsampwidth(params.sampwidth)
        w.setframerate(sr)
        w.writeframes(frames)
    return True, f'{dst.stat().st_size} bytes'
