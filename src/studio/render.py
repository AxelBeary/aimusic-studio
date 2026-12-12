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
    # Fixed argv, no shell: paths stay data, never command text.
    cmd = [str(fs), '-ni', '-g', str(gain), '-F', str(wav),
           '-r', str(sr), str(soundfont), str(midi)]
    t0 = time.time()
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           shell=False, check=False)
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




def apply_mix(src, dst, *, mute=(), solo=None, gains=None) -> tuple[bool, str]:
    """Write a copy with muted tracks emptied and per-track volume/pan applied.

    gains: {track_index: (volume 0-127, pan 0-127)} — written as CC7/CC10 at
    tick 0 so the renderer (and any later DAW import) hears the mix settings.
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
    mix = {int(k): v for k, v in (gains or {}).items()}
    for i, tr in enumerate(mid.tracks):
        if i in blocked:
            new = mido.MidiTrack()
            for msg in tr:
                if msg.is_meta:
                    new.append(msg.copy())
            mid.tracks[i] = new
            continue
        if i not in mix:
            continue
        vol, pan = mix[i]
        ch = _dominant_channel(tr)
        for control, value in ((7, vol), (10, pan)):
            found = False
            for msg in tr:
                if (msg.type == 'control_change' and msg.channel == ch
                        and msg.control == control):
                    msg.value = max(0, min(127, int(value)))
                    found = True
                    break
            if not found:
                insert_at = 0
                new_msg = mido.Message('control_change', channel=ch,
                                       control=control,
                                       value=max(0, min(127, int(value))), time=0)
                tr.insert(insert_at, new_msg)
    dst.parent.mkdir(parents=True, exist_ok=True)
    mid.save(str(dst))
    return True, f'{dst.stat().st_size} bytes'


def _dominant_channel(tr) -> int:
    counts: dict[int, int] = {}
    for msg in tr:
        if msg.type == 'note_on' and msg.velocity > 0:
            counts[msg.channel] = counts.get(msg.channel, 0) + 1
    if counts:
        return max(counts.items(), key=lambda kv: (kv[1], -kv[0]))[0]
    for msg in tr:
        if hasattr(msg, 'channel'):
            return msg.channel
    return 0


def mix_wavs(paths, dst) -> tuple[bool, str]:
    """Sum mono/stereo 16-bit WAVs into one file, clipping at int16 bounds."""
    import array
    paths = [Path(p) for p in paths]
    if not paths:
        return False, 'no stems to mix'
    frames = []
    fmt = None
    for p in paths:
        try:
            with wave.open(str(p), 'rb') as r:
                cur = (r.getnchannels(), r.getsampwidth(), r.getframerate())
                if fmt is None:
                    fmt = cur
                elif cur != fmt:
                    return False, f'format mismatch in {p.name}'
                data = r.readframes(r.getnframes())
        except (wave.Error, OSError) as e:
            return False, f'unreadable {p.name}: {e}'
        buf = array.array('h')
        buf.frombytes(data[:len(data) - (len(data) % 2)])
        frames.append(buf)
    length = max(len(f) for f in frames)
    # accumulate in 32-bit so 32767 + 32767 does not overflow before clipping
    acc = array.array('i', [0]) * length
    for buf in frames:
        for i, v in enumerate(buf):
            acc[i] += v
    out = array.array('h', [0]) * length
    for i, v in enumerate(acc):
        out[i] = 32767 if v > 32767 else (max(v, -32768))
    channels, width, rate = fmt
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(dst), 'wb') as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(out.tobytes())
    return True, f'{dst.stat().st_size} bytes'


def render_stems(midi, out_dir, soundfont, fluidsynth=None, *, mute=(),
                 solo=None, gains=None, sr=44100, gain=0.6,
                 timeout=300) -> dict:
    """Render one WAV per note-bearing track, then a mixdown of all of them.

    Returns {ok, stems: [{index, name, path, bytes}], mix, detail}. Muted
    tracks are skipped; solo keeps only the soloed track(s).
    """
    import shutil
    fs = fluidsynth or shutil.which('fluidsynth')
    midi = Path(midi)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if not fs or not Path(fs).exists():
        return {'ok': False, 'detail': 'FluidSynth not found', 'stems': []}
    if not soundfont or not Path(soundfont).exists():
        return {'ok': False, 'detail': 'SoundFont not found', 'stems': []}
    try:
        mid = mido.MidiFile(str(midi))
    except (OSError, ValueError) as e:
        return {'ok': False, 'detail': f'unreadable midi: {e}', 'stems': []}
    blocked = {int(x) for x in (mute or [])}
    if solo:
        allowed = {int(x) for x in solo}
        blocked |= {i for i in range(len(mid.tracks)) if i not in allowed}
    stems, mixed = [], []
    for i, tr in enumerate(mid.tracks):
        if i in blocked:
            continue
        if not any(m.type == 'note_on' and m.velocity > 0 for m in tr):
            continue
        one = out_dir / f'stem-{i}.mid'
        ok, msg = filter_tracks(midi, one, solo=[i])
        if not ok:
            return {'ok': False, 'detail': msg, 'stems': stems}
        wav = out_dir / f'stem-{i}.wav'
        ok, dt, msg = render(one, wav, soundfont, fs, sr=sr, gain=gain,
                             timeout=timeout)
        if not ok:
            return {'ok': False, 'detail': f'track {i}: {msg}', 'stems': stems}
        stems.append({'index': i, 'name': tr.name or f'track {i}',
                      'path': str(wav), 'bytes': wav.stat().st_size,
                      'seconds': round(dt, 2)})
        mixed.append(wav)
    if not stems:
        return {'ok': False, 'detail': 'no note-bearing tracks to render',
                'stems': []}
    mix_path = out_dir / 'mixdown.wav'
    ok, msg = mix_wavs(mixed, mix_path)
    return {'ok': ok, 'stems': stems,
            'mix': str(mix_path) if ok else None,
            'detail': msg if not ok else f'{len(stems)} stems + mixdown'}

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
