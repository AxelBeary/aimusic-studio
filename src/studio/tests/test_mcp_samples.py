# -*- coding: utf-8 -*-
# MCP sample tools are thin pass-throughs; verify arguments and paths.
import json
import types

from studio import mcp_server, room


class FakeClient:
    def __init__(self):
        self.posts = []
        self.gets = []

    def post(self, path, body):
        self.posts.append((path, body))
        if body.get('remove'):
            return {'ok': True, 'removed': True}
        return {'binding': {'url': '/api/sample?piece=p&note=n'}}

    def get(self, path):
        self.gets.append(path)
        return {'ok': True, 'bindings': {}}


def _fake(monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(mcp_server, 'engine',
                        lambda: types.SimpleNamespace(paths=object()))
    monkeypatch.setattr(room, 'ensure_server', lambda _paths: (client, False))
    return client


def _payload(result):
    return json.loads(result['content'][0]['text'])


def test_bind_sample_forwards_only_known_fields(monkeypatch):
    client = _fake(monkeypatch)
    result = _payload(mcp_server.call('bind_sample', {
        'piece': 'song', 'note_id': 'n1', 'source': 'samples/a.wav',
        'gain': 0.5, 'loop': True, 'junk': 'ignored'}))
    assert result['url'].startswith('/api/sample')
    path, body = client.posts[-1]
    assert path == '/api/sample-bindings'
    assert body == {'piece': 'song', 'note_id': 'n1', 'source': 'samples/a.wav',
                    'gain': 0.5, 'loop': True}




def test_mcp_exposes_track_sample_tools(monkeypatch):
    names = {t['name'] for t in mcp_server.TOOLS}
    assert {'bind_track_sample', 'list_track_samples', 'unbind_track_sample'} <= names
    client = _fake(monkeypatch)
    _payload(mcp_server.call('bind_track_sample', {
        'piece': 'song', 'track': 1, 'source': 'samples/a.wav', 'root_pitch': 48}))
    path, body = client.posts[-1]
    assert path == '/api/track-samples' and body['root_pitch'] == 48
    _payload(mcp_server.call('list_track_samples', {'piece': 'song'}))
    assert client.gets[-1] == '/api/track-samples?piece=song'
    _payload(mcp_server.call('unbind_track_sample', {'piece': 'song', 'track': 1}))
    assert client.posts[-1][1]['remove'] is True



def test_mcp_sample_info(monkeypatch):
    client = _fake(monkeypatch)
    _payload(mcp_server.call('sample_info', {'source': 'samples/a.wav'}))
    assert client.gets[-1] == '/api/sample-info?source=samples%2Fa.wav'

def test_list_and_unbind_sample(monkeypatch):
    client = _fake(monkeypatch)
    _payload(mcp_server.call('list_sample_bindings', {'piece': 'song'}))
    assert client.gets[-1] == '/api/sample-bindings?piece=song'
    _payload(mcp_server.call('unbind_sample', {'piece': 'song', 'note_id': 'n1'}))
    path, body = client.posts[-1]
    assert path == '/api/sample-bindings' and body['remove'] is True
