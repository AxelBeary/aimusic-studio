# -*- coding: utf-8 -*-
# CLI/engine sample binding parity (browser + MCP + CLI share the sidecar).
import json
from pathlib import Path

import mido
import pytest

from studio import cli
from studio.config import Paths
from studio.engine import Engine


def _root(tmp_path):
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mid.add_track('Lead')
    track.append(mido.Message('note_on', note=60, velocity=80, time=0))
    track.append(mido.Message('note_off', note=60, velocity=0, time=240))
    mid.save(tmp_path / 'song.mid')
    (tmp_path / 'samples').mkdir()
    (tmp_path / 'samples' / 'kick.wav').write_bytes(b'RIFF-x')
    return tmp_path


def _engine(root):
    paths = Paths(root, root / '.aimusic-studio', None, None)
    return Engine(paths.ensure())


def test_engine_bind_list_unbind(tmp_path):
    root = _root(tmp_path)
    eng = _engine(root)
    piece = eng.find('song')
    note_id = '0:0:60:0:0'
    assert eng.sample_bindings(piece) == {}
    res = eng.bind_sample(piece, note_id, 'samples/kick.wav',
                          gain=0.5, pitch_shift_semitones=12, loop=True)
    assert res['binding']['gain'] == 0.5
    assert eng.sample_bindings(piece)[note_id]['loop'] is True
    assert eng.unbind_sample(piece, note_id)['removed'] is True
    assert eng.unbind_sample(piece, note_id)['removed'] is False
    assert eng.sample_bindings(piece) == {}


def test_engine_bind_rejects_unknown_note_and_bad_source(tmp_path):
    root = _root(tmp_path)
    eng = _engine(root)
    piece = eng.find('song')
    with pytest.raises(ValueError):
        eng.bind_sample(piece, '0:999:60:0:0', 'samples/kick.wav')
    with pytest.raises(ValueError):
        eng.bind_sample(piece, '0:0:60:0:0', '../outside.wav')
    with pytest.raises(ValueError):
        eng.bind_sample(piece, '0:0:60:0:0', 'samples/kick.txt')


def test_cli_samples_roundtrip(tmp_path, capsys):
    root = _root(tmp_path)
    assert cli.main(['--root', str(root), 'samples', 'bind', 'song',
                     '--note', '0:0:60:0:0', '--source', 'samples/kick.wav']) == 0
    out = capsys.readouterr().out
    assert json.loads(out)['binding']['source'] == 'samples/kick.wav'
    assert cli.main(['--root', str(root), 'samples', 'list', 'song']) == 0
    listed = json.loads(capsys.readouterr().out)
    assert '0:0:60:0:0' in listed['bindings']
    assert cli.main(['--root', str(root), 'samples', 'unbind', 'song',
                     '--note', '0:0:60:0:0']) == 0



def test_engine_and_cli_track_samples(tmp_path, capsys):
    root = _root(tmp_path)
    eng = _engine(root)
    piece = eng.find('song')
    res = eng.bind_track_sample(piece, 0, 'samples/kick.wav',
                                root_pitch=48, gain=1.5, loop=True)
    assert res['binding']['root_pitch'] == 48
    assert eng.track_bindings(piece)['0']['gain'] == 1.5
    assert cli.main(['--root', str(root), 'samples', 'track-list', 'song']) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed['bindings']['0']['loop'] is True
    assert cli.main(['--root', str(root), 'samples', 'unbind-track', 'song',
                     '--track', '0']) == 0
    assert json.loads(capsys.readouterr().out)['removed'] is True
    assert eng.track_bindings(piece) == {}

def test_cli_reports_bad_source_without_traceback(tmp_path):
    import subprocess
    import sys
    root = _root(tmp_path)
    src = Path(__file__).resolve().parents[2]
    proc = subprocess.run([sys.executable, '-m', 'studio.cli', '--root', str(root),
                           'samples', 'bind', 'song', '--note', '0:0:60:0:0',
                           '--source', '../x.wav'],
                          cwd=str(src), capture_output=True, text=True)
    assert proc.returncode == 1
    assert 'Traceback' not in proc.stderr
    assert 'source must stay inside the music root' in proc.stderr

def test_cli_reports_unknown_piece_without_traceback(tmp_path):
    import subprocess
    import sys
    root = _root(tmp_path)
    src = Path(__file__).resolve().parents[2]
    proc = subprocess.run([sys.executable, '-m', 'studio.cli', '--root', str(root),
                           'samples', 'list', 'nope'],
                          cwd=str(src), capture_output=True, text=True)
    assert proc.returncode == 1
    assert 'Traceback' not in proc.stderr
    assert 'unknown piece' in proc.stderr


