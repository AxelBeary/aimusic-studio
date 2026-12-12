"""Tests for local Studio discovery used by MCP."""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from studio import room
from studio.config import Paths

_HOLD_LOCK = '''
import sys, time
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from studio import room
from studio.config import Paths
p = Paths(Path(sys.argv[2]), Path(sys.argv[3]), None, None)
with room._startup_lock(p):
    print('held', flush=True)
    time.sleep(float(sys.argv[4]))
'''


@pytest.mark.skipif(os.name != 'nt', reason='msvcrt locks are Windows-only')
def test_startup_lock_waits_instead_of_reading_a_locked_byte(tmp_path):
    # rev-cowrite B-1: read(1) before msvcrt.locking raised PermissionError in
    # 0.0s whenever another process held the byte, so LK_LOCK never waited.
    paths = Paths(tmp_path, tmp_path / '.aimusic-studio', None, None).ensure()
    script = tmp_path / 'hold_lock.py'
    script.write_text(_HOLD_LOCK, encoding='utf-8')
    src = Path(__file__).resolve().parents[2]
    proc = subprocess.Popen([sys.executable, str(script), str(src),
                             str(paths.root), str(paths.data), '1.5'],
                            stdout=subprocess.PIPE, text=True)
    try:
        assert proc.stdout.readline().strip() == 'held'
        started = time.monotonic()
        with room._startup_lock(paths):
            waited = time.monotonic() - started
    finally:
        proc.wait(timeout=10)
    assert waited >= 0.5, f'lock did not wait ({waited:.2f}s)'


def test_registered_custom_port_is_discovered(tmp_path, monkeypatch):
    paths = Paths(tmp_path, tmp_path / '.aimusic-studio', None, None).ensure()
    room.Client(18891, paths).write_state({'port': 18891, 'host': '192.0.2.22', 'pid': 1234})
    seen = []

    def alive(port, candidate_paths, timeout=0.6, host='127.0.0.1'):
        seen.append((port, host))
        return port == 18891 and candidate_paths.root == paths.root

    monkeypatch.setattr(room, '_alive', alive)
    assert room.find_port(paths, ports=()) == 18891
    assert seen == [(18891, '192.0.2.22')]
    assert room.Client(18891, paths).host == '192.0.2.22'
    client, fresh = room.ensure_server(paths, ports=())
    assert fresh is False and client.host == '192.0.2.22'


def test_open_window_uses_registered_non_loopback_host(monkeypatch, tmp_path):
    client = type('Client', (), {'host': '192.0.2.22', 'port': 18891,
                                 'say': lambda self, text: None})()
    monkeypatch.setattr(room, 'ensure_server', lambda _paths: (client, False))
    url, fresh, used = room.open_window(Paths(tmp_path, tmp_path, None, None), browser=False)
    assert url == 'http://192.0.2.22:18891/'
    assert not fresh and used is client


def test_startup_lock_has_persistent_per_library_file(tmp_path):
    paths = Paths(tmp_path, tmp_path / '.aimusic-studio', None, None)
    with room._startup_lock(paths):
        assert (paths.data / 'room_startup.lock').is_file()


def test_manual_server_registers_then_waits_for_health_before_unlock(monkeypatch):
    import argparse
    from pathlib import Path

    from studio import cli
    from studio.config import Paths

    paths = Paths(Path('unused').resolve(), Path('unused-data').resolve(), None, None)
    fake_server = type('Server', (), {'server_address': ('127.0.0.1', 18892),
                                     'serve_forever': lambda self: None,
                                     'shutdown': lambda self: None})()
    class fake_client:
        def __init__(self, port, client_paths, host=None):
            self.port = port
            self.paths = client_paths
            self.host = host
        def write_state(self, row, *, replace_instance=False):
            events.append('register')
            assert replace_instance is True
            assert row['instance_id']
    events = []

    class Room:
        Client = fake_client
        @staticmethod
        def _startup_lock(_paths):
            from contextlib import contextmanager

            @contextmanager
            def lock():
                events.append('lock')
                yield
                events.append('unlock')

            return lock()
        @staticmethod
        def find_port(_paths, host='127.0.0.1'):
            events.append('find')
            return None
        @staticmethod
        def _alive(_port, _paths, timeout=0.6, host='127.0.0.1'):
            events.append(('health', host))
            return True

    class ServerModule:
        @staticmethod
        def serve(*args, **kwargs):
            events.append('bind')
            return fake_server

    monkeypatch.setattr(cli, '_pieces', lambda _args: (paths, []))
    from types import SimpleNamespace
    monkeypatch.setattr(cli, 'time', SimpleNamespace(time=lambda: 0,
                                                     monotonic=lambda: 1,
                                                     sleep=lambda _: None))
    monkeypatch.setattr('studio.room._startup_lock', Room._startup_lock)
    monkeypatch.setattr('studio.room.Client', fake_client)
    monkeypatch.setattr('studio.room.find_port', Room.find_port)
    monkeypatch.setattr('studio.room._alive', Room._alive)
    # Exercise the startup ordering helper without entering serve_forever.
    monkeypatch.setattr('studio.cli.threading.Thread',
                        lambda **kwargs: type('Thread', (), {'start': lambda self: events.append('serve'),
                                                             'join': lambda self: None})())
    monkeypatch.setattr('studio.server.serve', ServerModule.serve)
    monkeypatch.delenv('AIMUSIC_STARTUP_LOCK_HELD', raising=False)
    args = argparse.Namespace(host='192.0.2.1', port=18892)
    cli.cmd_serve(args)
    assert events == ['lock', 'find', 'bind', 'register', 'serve', ('health', args.host), 'unlock']


def test_default_serve_reuses_registered_custom_host(monkeypatch, tmp_path, capsys):
    import argparse
    from contextlib import nullcontext

    from studio import cli
    paths = Paths(tmp_path, tmp_path, None, None)
    calls = []
    class ExistingClient:
        def __init__(self, port, client_paths):
            self.host = '192.0.2.22'
    monkeypatch.setattr(cli, '_pieces', lambda _: (paths, []))
    monkeypatch.setattr(room, '_startup_lock', lambda _: nullcontext())
    monkeypatch.setattr(room, 'find_port', lambda *args, **kwargs: calls.append((args, kwargs)) or 18894)
    monkeypatch.setattr(room, 'Client', ExistingClient)
    monkeypatch.setattr('studio.server.serve', lambda *a, **k: (_ for _ in ()).throw(AssertionError('must reuse')))
    cli.cmd_serve(argparse.Namespace(host='127.0.0.1', port=8770))
    assert calls == [((paths,), {})]
    assert 'http://192.0.2.22:18894/' in capsys.readouterr().out


def test_state_updates_replace_atomically_during_room_discovery(monkeypatch, tmp_path):
    import threading
    paths = Paths(tmp_path, tmp_path / '.aimusic-studio', None, None).ensure()
    client = room.Client(18895, paths, host='192.0.2.22')
    client.write_state({'port': 18895, 'host': '192.0.2.22', 'pid': 1, 'last_seen': 4})
    ready, release = threading.Event(), threading.Event()
    original_replace = room.os.replace

    def blocking_replace(source, destination):
        ready.set()
        assert release.wait(5)
        original_replace(source, destination)

    monkeypatch.setattr(room.os, 'replace', blocking_replace)
    thread = threading.Thread(target=lambda: client.write_state({'last_seen': 5}))
    thread.start()
    assert ready.wait(5)
    state = client.read_state()
    assert state == {'port': 18895, 'host': '192.0.2.22', 'pid': 1, 'last_seen': 4}
    seen = []
    monkeypatch.setattr(room, '_alive', lambda port, candidate, timeout=0.6, host='127.0.0.1':
                        seen.append((port, host)) or True)
    assert room.find_port(paths, ports=()) == 18895
    assert seen == [(18895, '192.0.2.22')]
    release.set()
    thread.join(5)
    assert not thread.is_alive()
    assert client.read_state()['last_seen'] == 5


def test_ensure_server_timeout_terminates_late_child(monkeypatch, tmp_path):
    paths = Paths(tmp_path, tmp_path / '.aimusic-studio', None, None).ensure()
    class Child:
        pid = 77
        def __init__(self):
            self.terminated = False
            self.waited = False
        def terminate(self):
            self.terminated = True
        def wait(self, timeout=None):
            self.waited = True
            return 0
        def kill(self):
            raise AssertionError('termination should have completed')
    child = Child()
    captured = {}

    def fake_popen(cmd, **kw):
        captured['cmd'] = cmd
        captured['kw'] = kw
        return child

    monkeypatch.setattr(room.subprocess, 'Popen', fake_popen)
    monkeypatch.setattr(room.time, 'sleep', lambda _: None)
    monkeypatch.setattr(room, 'find_port', lambda *a, **k: None)
    try:
        room.ensure_server(paths, ports=(18898,))
    except SystemExit as error:
        assert 'server did not come up' in str(error)
    else:
        raise AssertionError('expected startup timeout')
    assert child.terminated and child.waited
    assert isinstance(captured['cmd'], list)
    assert captured['kw'].get('shell') is False


def test_ensure_server_interrupt_reaps_child_before_unlock(monkeypatch, tmp_path):
    paths = Paths(tmp_path, tmp_path / '.aimusic-studio', None, None).ensure()
    class Child:
        pid = 78
        terminated = False
        waited = False
        def terminate(self):
            self.terminated = True
        def wait(self, timeout=None):
            self.waited = True
            return 0
        def kill(self):
            raise AssertionError('termination should have completed')
    child = Child()
    monkeypatch.setattr(room.subprocess, 'Popen', lambda *a, **k: child)
    monkeypatch.setattr(room.time, 'sleep', lambda _: (_ for _ in ()).throw(KeyboardInterrupt()))
    monkeypatch.setattr(room, 'find_port', lambda *a, **k: None)
    try:
        room.ensure_server(paths, ports=(18899,))
    except KeyboardInterrupt:
        pass
    else:
        raise AssertionError('expected Ctrl+C')
    assert child.terminated and child.waited
    with room._startup_lock(paths):
        assert (paths.data / 'room_startup.lock').is_file()


def test_new_room_resets_old_last_seen_and_rejects_late_writer(tmp_path):
    paths = Paths(tmp_path, tmp_path / '.aimusic-studio', None, None).ensure()
    old = room.Client(18896, paths, host='192.0.2.22')
    old.write_state({'port': 18896, 'host': '192.0.2.22', 'pid': 1,
                     'instance_id': 'old-room', 'last_seen': 17}, replace_instance=True)
    late_listener = room.Client(18896, paths)
    new = room.Client(18897, paths, host='192.0.2.23')
    new.write_state({'port': 18897, 'host': '192.0.2.23', 'pid': 2,
                     'instance_id': 'new-room'}, replace_instance=True)
    assert 'last_seen' not in new.read_state()
    late_listener.write_state({'last_seen': 99})
    state = new.read_state()
    assert state == {'port': 18897, 'host': '192.0.2.23', 'pid': 2,
                     'instance_id': 'new-room'}


def test_client_post_uses_registered_host(monkeypatch, tmp_path):
    seen = []

    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return None
        def read(self):
            return b'{}'

    def open_url(req, timeout=60):
        seen.append(req.full_url)
        return Response()

    monkeypatch.setattr(room.urllib.request, 'urlopen', open_url)
    client = room.Client(18891, Paths(tmp_path, tmp_path, None, None), host='192.0.2.22')
    client.post('/api/say', {'text': 'hello'})
    assert seen == ['http://192.0.2.22:18891/api/say']


def test_ensure_server_preserves_host_registered_by_child(monkeypatch, tmp_path):
    paths = Paths(tmp_path, tmp_path / '.aimusic-studio', None, None).ensure()
    calls = {'n': 0}

    def find(_paths, ports, host=None):
        calls['n'] += 1
        if calls['n'] == 1:
            return None
        room.Client(18894, paths, host='192.0.2.22').write_state(
            {'port': 18894, 'host': '192.0.2.22', 'pid': 11})
        return 18894

    monkeypatch.setattr(room, 'find_port', find)
    monkeypatch.setattr(room.subprocess, 'Popen', lambda *a, **k: type('Proc', (), {'pid': 12})())
    monkeypatch.setattr(room.time, 'sleep', lambda _: None)
    client, fresh = room.ensure_server(paths, host='192.0.2.22', ports=(18894,))
    assert fresh is True and client.host == '192.0.2.22'
    state = room.Client(18894, paths).read_state()
    assert state['host'] == '192.0.2.22'
