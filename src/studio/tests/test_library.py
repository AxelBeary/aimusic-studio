import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from studio import library  # noqa: E402
from studio.config import normalize_path  # noqa: E402


def touch(p: Path, data=b'MThd\x00\x00\x00\x06\x00\x00\x00\x01\x01\xe0'):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)


def test_pairs_midi_with_sibling_audio(tmp_path):
    touch(tmp_path / 'midi' / 'song.mid')
    (tmp_path / 'midi' / 'song.wav').write_bytes(b'RIFF')
    pieces = library.discover(tmp_path)
    assert len(pieces) == 1
    assert pieces[0].audio is not None


def test_skips_archive_dirs(tmp_path):
    touch(tmp_path / 'midi' / 'keep.mid')
    touch(tmp_path / '_旧版留档' / 'old.mid')
    touch(tmp_path / 'archive' / 'older.mid')
    pieces = library.discover(tmp_path)
    titles = [p.title for p in pieces]
    assert titles == ['keep']


def test_prefers_full_over_stems(tmp_path):
    touch(tmp_path / 'build' / 'song' / 'midi' / '_full.mid')
    touch(tmp_path / 'build' / 'song' / 'midi' / 'piano.mid')
    touch(tmp_path / 'build' / 'song' / 'midi' / 'bass.mid')
    pieces = library.discover(tmp_path)
    assert len(pieces) == 1
    assert pieces[0].title == 'song'


def test_full_finds_audio_by_slug(tmp_path):
    touch(tmp_path / 'build' / 'song' / 'midi' / '_full.mid')
    (tmp_path / 'out').mkdir(parents=True)
    (tmp_path / 'out' / 'song.wav').write_bytes(b'RIFF')
    pieces = library.discover(tmp_path)
    assert pieces[0].audio is not None


def test_single_file_mode(tmp_path):
    touch(tmp_path / 'x.mid')
    pieces = library.single(tmp_path / 'x.mid')
    assert len(pieces) == 1 and pieces[0].id == 'x'


def test_normalize_path_msys():
    if __import__('os').name != 'nt':
        return
    assert str(normalize_path('/e/music')) == 'E:\\music'
