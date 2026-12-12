"""The two-way channel between the window and the agent.

Why this exists
---------------
MCP is request/response from the agent outward. It has no path for "the human
clicked something and wants the agent to know". Elicitation is also
server-initiated. So the other half has to be built: a local mailbox the agent
can block on.

Two directions:
  agent -> window : POST /api/say        (shows up in the chat pane)
  window -> agent : POST /api/say {from:human}
                    GET  /api/inbox?since=N&wait=25   (long-poll, blocks)

The UI needs a plain URL it can open, so this module also brings up the server
if it isn't running yet.
"""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from uuid import uuid4

from .config import Paths

DEFAULT_PORTS = tuple(range(8770, 8782))


# ────────────────────────── transport ──────────────────────────
def _client_host(host: str) -> str:
    return '127.0.0.1' if host in ('', '0.0.0.0', '::') else host


def _alive(port: int, paths: Paths, timeout: float = 0.6, host: str = '127.0.0.1') -> bool:
    host = _client_host(host)
    try:
        with urllib.request.urlopen(f'http://{host}:{port}/api/health',
                                    timeout=timeout) as r:
            health = json.load(r)
            return (health.get('studio') is True
                    and Path(health['root']).resolve() == paths.root.resolve()
                    and Path(health['data']).resolve() == paths.data.resolve())
    except Exception:
        return False


class Client:
    """Talks to a running server. Created with an explicit port or by discovery."""

    def __init__(self, port: int, paths: Paths, host: str | None = None):
        self.port = port
        self.paths = paths
        try:
            state = json.loads((paths.data / 'room_state.json').read_text(encoding='utf-8'))
        except Exception:
            state = {}
        self.host = _client_host(host or state.get('host') or '127.0.0.1')
        self.instance_id = state.get('instance_id')

    # ---- state file helpers ----
    @property
    def _state_file(self) -> Path:
        return self.paths.data / 'room_state.json'

    def read_state(self) -> dict:
        try:
            return json.loads(self._state_file.read_text(encoding='utf-8'))
        except Exception:
            return {}

    def write_state(self, d: dict, *, replace_instance: bool = False) -> None:
        self._state_file.parent.mkdir(parents=True, exist_ok=True)
        with _state_lock(self.paths):
            current = self.read_state()
            current_id = current.get('instance_id')
            if self.instance_id and current_id != self.instance_id:
                return  # a delayed writer from a stopped Studio instance
            if replace_instance:
                state = dict(d)  # a restarted room has its own sequence and cursor
            else:
                if current_id and not self.instance_id and d.get('instance_id') != current_id:
                    return
                state = {**current, **d}
                if 'last_seen' in d and 'last_seen' in current:
                    state['last_seen'] = max(current['last_seen'], d['last_seen'])
            tmp = self._state_file.with_name(
                f'.{self._state_file.name}.{os.getpid()}.{uuid4().hex}.tmp')
            try:
                tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
                os.replace(tmp, self._state_file)
                self.instance_id = state.get('instance_id')
            finally:
                tmp.unlink(missing_ok=True)

    # ---- HTTP ----
    def get(self, path: str, timeout: float = 60):
        with urllib.request.urlopen(f'http://{self.host}:{self.port}{path}',
                                    timeout=timeout) as r:
            return json.loads(r.read().decode('utf-8'))

    def post(self, path: str, body: dict, timeout: float = 60):
        data = json.dumps(body, ensure_ascii=False).encode('utf-8')
        req = urllib.request.Request(f'http://{self.host}:{self.port}{path}',
                                     data=data,
                                     headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode('utf-8'))

    # ---- verbs ----
    def say(self, text: str, frm: str = 'ai', kind: str = 'text', payload=None) -> dict:
        res = self.post('/api/say', {'from': frm, 'text': text,
                                     'kind': kind, 'payload': payload})
        return res['message']

    def listen(self, wait: float = 30, since: int | None = None):
        """Return (messages, timed_out). Blocks up to `wait` seconds."""
        if since is None:
            since = int(self.read_state().get('last_seen') or 0)
        res = self.get(f'/api/inbox?since={since}&wait={int(min(55, wait))}',
                       timeout=min(55, wait) + 15)
        if res.get('messages'):
            st = self.read_state()
            st['last_seen'] = res['seq']
            self.write_state(st)
        return res.get('messages') or [], bool(res.get('timed_out'))


# ────────────────────────── discovery / launch ──────────────────────────
def find_port(paths: Paths, ports=DEFAULT_PORTS, host: str | None = None) -> int | None:
    st = {}
    try:
        st = json.loads((paths.data / 'room_state.json').read_text(encoding='utf-8'))
    except Exception:  # no state yet, or unreadable: fall back to probing ports
        st = {}
    host = _client_host(host or st.get('host') or '127.0.0.1')
    p = st.get('port')
    if isinstance(p, int) and _alive(p, paths, host=host):
        return p
    for port in ports:
        if _alive(port, paths, host=host):
            return port
    return None


@contextlib.contextmanager
def _file_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as handle:
        if os.name == 'nt':
            import msvcrt
            # The lock covers byte 0.  Seed it WITHOUT a read: msvcrt locks
            # are mandatory for reads too, so read(1) before the lock raises
            # PermissionError whenever another process holds it and the
            # LK_LOCK wait never runs (rev-cowrite B-1).
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b'0')
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def _startup_lock(paths: Paths):
    """Serialize server discovery and launch across processes for this library."""
    with _file_lock(paths.data / 'room_startup.lock'):
        yield


@contextlib.contextmanager
def _state_lock(paths: Paths):
    """Serialize read/merge/replace so stale room-state writes cannot win."""
    with _file_lock(paths.data / 'room_state.lock'):
        yield


def _stop_child(proc) -> None:
    """Terminate and reap a spawned server before releasing its startup lock."""
    try:
        proc.terminate()
    except OSError:
        pass
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=3)


def ensure_server(paths: Paths, host: str | None = None, ports=DEFAULT_PORTS) -> tuple[Client, bool]:
    """Return (client, freshly_started), coordinating process-wide startup."""
    with _startup_lock(paths):
        port = find_port(paths, ports, host=host)
        if port:
            return Client(port, paths, host=host), False

        host = _client_host(host or '127.0.0.1')
        creationflags = 0
        if os.name == 'nt':
            creationflags = 0x00000008 | 0x00000200   # DETACHED_PROCESS | NEW_PROCESS_GROUP
        cmd = [sys.executable, '-m', 'studio.cli', 'serve',
               '--root', str(paths.root), '--host', host, '--port', str(ports[0])]
        env = {**os.environ, 'AIMUSIC_DATA': str(paths.data.resolve()),
               'AIMUSIC_STARTUP_LOCK_HELD': '1'}
        package_parent = str(Path(__file__).resolve().parents[1])
        env['PYTHONPATH'] = os.pathsep.join(filter(None, (package_parent, env.get('PYTHONPATH'))))
        proc = subprocess.Popen(cmd, cwd=str(paths.root), creationflags=creationflags, env=env,
                                shell=False,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                stdin=subprocess.DEVNULL)
        try:
            for _ in range(80):
                time.sleep(0.25)
                p = find_port(paths, ports, host=host)
                if p:
                    c = Client(p, paths, host=host)
                    c.write_state({'port': p, 'host': host, 'pid': proc.pid,
                                   'opened_at': time.time()})
                    return c, True
        except BaseException:
            # Includes Ctrl+C: the child bypasses startup locking while this
            # parent owns it, so never release the lock with a live child.
            _stop_child(proc)
            raise
        _stop_child(proc)
        raise SystemExit('server did not come up; check that no other process holds '
                         f'ports {ports[0]}-{ports[-1]}')


def open_window(paths: Paths, *, say: str | None = None,
                browser: bool = True) -> tuple[str, bool, Client]:
    client, fresh = ensure_server(paths)
    url = f'http://{client.host}:{client.port}/'
    if browser:
        webbrowser.open(url)
    if say:
        client.say(say)
    return url, fresh, client
