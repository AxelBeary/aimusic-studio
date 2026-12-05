"""Tests for local Studio discovery used by MCP."""

from studio import room
from studio.config import Paths


def test_registered_custom_port_is_discovered(tmp_path, monkeypatch):
    paths = Paths(tmp_path, tmp_path / '.aimusic-studio', None, None).ensure()
    room.Client(18891, paths).write_state({'port': 18891, 'pid': 1234})
    seen = []

    def alive(port, candidate_paths, timeout=0.6, host='127.0.0.1'):
        seen.append(port)
        return port == 18891 and candidate_paths.root == paths.root

    monkeypatch.setattr(room, '_alive', alive)
    assert room.find_port(paths, ports=()) == 18891
    assert seen == [18891]


def test_startup_lock_has_persistent_per_library_file(tmp_path):
    paths = Paths(tmp_path, tmp_path / '.aimusic-studio', None, None)
    with room._startup_lock(paths):
        assert (paths.data / 'room_startup.lock').is_file()


def test_manual_server_registers_then_waits_for_health_before_unlock(monkeypatch):
    import argparse
    from studio import cli
    from pathlib import Path
    from studio.config import Paths

    paths = Paths(Path('unused').resolve(), Path('unused-data').resolve(), None, None)
    fake_server = type('Server', (), {'server_address': ('127.0.0.1', 18892),
                                     'serve_forever': lambda self: None,
                                     'shutdown': lambda self: None})()
    class fake_client:
        def __init__(self, port, client_paths):
            self.port = port
            self.paths = client_paths
        def write_state(self, row):
            events.append('register')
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
