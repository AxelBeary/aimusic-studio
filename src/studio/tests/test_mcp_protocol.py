"""Protocol and tool-surface tests for the MCP stdio server."""
import io
import json
import sys
import urllib.error
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from studio import mcp_server  # noqa: E402


def _tools():
    return {t['name']: t for t in mcp_server.TOOLS}


def test_tool_names_are_unique_and_within_budget():
    names = [t['name'] for t in mcp_server.TOOLS]
    assert len(names) == len(set(names))
    # 上限而非等值：新增工具不必改测试；但暴涨到超限时会失败，
    # 提醒先想清楚是不是把窗口/房间类工具塞进了引擎面。
    assert len(names) <= 40, f'{len(names)} tools exceeds the 40-tool ceiling'


def test_every_tool_has_complete_annotations():
    for tool in mcp_server.TOOLS:
        ann = tool['annotations']
        assert set(ann) == {'readOnlyHint', 'destructiveHint',
                            'idempotentHint', 'openWorldHint'}, tool['name']
        assert all(isinstance(v, bool) for v in ann.values()), tool['name']


READ_ONLY = {
    'listen', 'list_pieces', 'get_piece', 'read_notes', 'proposal_status',
    'list_ops', 'list_instruments', 'read_selection', 'read_pending_edits',
    'history', 'analyze', 'run_tests', 'list_annotations', 'annotation_context',
    'list_sample_bindings', 'list_track_samples', 'sample_info',
}
WRITE = {'apply_op', 'add_notes', 'delete_notes', 'set_track', 'save_patch',
         'set_cc', 'edit_meta', 'quick_preview', 'render_stems',
         'bind_sample', 'unbind_sample', 'bind_track_sample',
         'unbind_track_sample', 'annotation'}


def test_read_only_tools_are_marked():
    tools = _tools()
    for name in READ_ONLY:
        assert tools[name]['annotations']['readOnlyHint'] is True, name
        assert tools[name]['annotations']['destructiveHint'] is False, name
    for name in WRITE:
        assert tools[name]['annotations']['readOnlyHint'] is False, name


def _refs(node):
    if isinstance(node, dict):
        if '$ref' in node:
            yield node['$ref']
        for value in node.values():
            yield from _refs(value)
    elif isinstance(node, list):
        for value in node:
            yield from _refs(value)


def test_schemas_are_objects_with_resolvable_defs():
    for tool in mcp_server.TOOLS:
        schema = tool['inputSchema']
        assert schema['type'] == 'object', tool['name']
        defs = schema.get('$defs') or {}
        for ref in _refs(schema):
            assert ref.startswith('#/$defs/'), (tool['name'], ref)
            assert ref.rsplit('/', 1)[-1] in defs, (tool['name'], ref)
        for key in schema.get('required', ()):
            assert key in schema['properties'], (tool['name'], key)


# Tools that turn the source MIDI into a new derived file, so a stale read must
# not silently overwrite a newer edit. Rendering, previewing and sample binding
# write other artifacts and are checked separately.
DERIVING = {'apply_op', 'add_notes', 'delete_notes', 'set_track', 'save_patch',
            'set_cc', 'edit_meta', 'offset'}


def test_write_tools_expose_optional_base_and_proposal_requires_it():
    tools = _tools()
    for name in DERIVING:
        assert 'base' in tools[name]['inputSchema']['properties'], name
        assert 'base' not in tools[name]['inputSchema'].get('required', ()), name
    assert 'base' in tools['propose_patch']['inputSchema']['required']


def test_review_only_blocks_direct_calls_before_dispatch(monkeypatch):
    def unexpected(*args):
        pytest.fail('a disabled tool reached dispatch')

    monkeypatch.setattr(mcp_server, 'call', unexpected)
    visible = mcp_server.handle({'method': 'tools/list'}, review_only=True)['result']['tools']
    names = {tool['name'] for tool in visible}
    assert names == mcp_server.REVIEW_TOOLS
    assert {'read_notes', 'propose_patch', 'proposal_status', 'analyze'} <= names
    assert not names.intersection(WRITE | DERIVING)
    for name in (_tools().keys() - names) | {'unknown_future_tool'}:
        response = mcp_server.handle({'method': 'tools/call', 'params': {'name': name}},
                                     review_only=True)['result']
        assert response['isError'] and 'propose_patch' in response['content'][0]['text']
    assert mcp_server.handle({'method': 'tools/list'})['result']['tools'] == mcp_server.TOOLS


def test_proposal_parameters_are_discoverable():
    patch = _tools()['propose_patch']['inputSchema']['properties']['patch']
    fields = patch['properties']
    assert set(fields) == {'updates', 'adds', 'deletes', 'track_edits', 'cc_edits', 'meta_edits'}
    assert fields['updates']['items']['required'] == ['id']
    assert fields['updates']['items']['properties']['velocity']['maximum'] == 127
    assert set(fields['adds']['items']['required']) == {
        'track', 'pitch', 'start_tick', 'duration_ticks', 'velocity'}
    assert fields['deletes']['items']['type'] == 'string'


def test_every_tool_has_a_handler(monkeypatch):
    from studio import room

    def unavailable(*args, **kwargs):
        raise RuntimeError('dispatch probe must not open a window or launch a server')

    monkeypatch.setattr(room, 'open_window', unavailable)
    monkeypatch.setattr(room, 'ensure_server', unavailable)
    # Inline dispatch: a name is handled iff it does not fall through to the
    # tail raise. Probe with an empty-argument call and accept any error that
    # is not "unknown tool".
    for tool in mcp_server.TOOLS:
        try:
            mcp_server.call(tool['name'], {})
        except mcp_server.UnknownTool:
            raise AssertionError(f"{tool['name']}: no handler branch")
        except Exception:
            pass


def test_analysis_tools_are_read_only_with_tight_schemas():
    tools = _tools()
    assert {'analyze', 'run_tests'} <= tools.keys()
    for name in ('analyze', 'run_tests'):
        annotations = tools[name]['annotations']
        assert annotations['readOnlyHint'] is True, name
        assert annotations['destructiveHint'] is False, name

    analyze = tools['analyze']['inputSchema']
    assert analyze['required'] == ['piece']
    assert set(analyze['properties']) == {'piece', 'measure_ticks', 'root',
                                          'mode'}
    assert analyze['properties']['measure_ticks']['minimum'] == 1
    assert analyze['properties']['root']['maximum'] == 11
    assert analyze['properties']['mode']['enum'] == ['major', 'minor']

    run_tests = tools['run_tests']['inputSchema']
    assert run_tests['required'] == ['piece']
    assert set(run_tests['properties']) == {'piece', 'script', 'script_path'}
    assert run_tests['anyOf'] == [{'required': ['script']},
                                  {'required': ['script_path']}]


@pytest.fixture
def eng(tmp_path):
    import mido

    from studio import engine
    from studio.config import resolve

    mid = mido.MidiFile(ticks_per_beat=480)
    meta = mido.MidiTrack()
    mid.tracks.append(meta)
    meta.append(mido.MetaMessage('set_tempo', tempo=500000, time=0))
    meta.append(mido.MetaMessage('time_signature', numerator=4, denominator=4,
                                 time=0))
    track = mido.MidiTrack()
    mid.tracks.append(track)
    track.append(mido.Message('note_on', note=60, velocity=90, time=0))
    track.append(mido.Message('note_off', note=60, velocity=0, time=480))
    mid.save(str(tmp_path / 'song.mid'))
    return engine.Engine(resolve(tmp_path))


def test_run_tests_tool_writes_no_files(eng, tmp_path, monkeypatch):
    script = tmp_path / 'checks.songtest'
    script.write_text('assert notes == 1\n', encoding='utf-8')
    before = set(tmp_path.rglob('*'))
    monkeypatch.setattr(mcp_server, 'engine', lambda: eng)
    res = mcp_server.call('run_tests', {'piece': 'song',
                                       'script_path': str(script)})
    payload = json.loads(res['content'][0]['text'])
    assert payload['summary'] == {'total': 1, 'passed': 1, 'failed': 0,
                                  'ok': True}
    assert set(tmp_path.rglob('*')) == before


def test_unknown_tool_fails_before_engine_or_server(monkeypatch):
    from studio import room

    def boom(*args, **kwargs):
        raise AssertionError('must not be reached for an unknown tool')

    monkeypatch.setattr(room, 'ensure_server', boom)
    monkeypatch.setattr(mcp_server, 'engine', boom)
    with pytest.raises(mcp_server.UnknownTool):
        mcp_server.call('no-such-tool', {})


def test_engine_tool_does_not_start_server(monkeypatch):
    from studio import room

    def boom(*args, **kwargs):
        raise AssertionError('engine tools must not start the HTTP server')

    monkeypatch.setattr(room, 'ensure_server', boom)
    monkeypatch.setattr(mcp_server, 'engine', lambda: object())
    rows = json.loads(mcp_server.call('list_ops', {})['content'][0]['text'])
    assert rows and all({'name', 'help'} <= row.keys() for row in rows)


def test_room_tool_still_uses_server(monkeypatch):
    from studio import room
    calls = []

    class FakeClient:
        def say(self, text):
            calls.append(text)
            return {'seq': 1}

    class FakeEngine:
        paths = object()

    monkeypatch.setattr(room, 'ensure_server',
                        lambda paths: (FakeClient(), False))
    monkeypatch.setattr(mcp_server, 'engine', lambda: FakeEngine())
    res = mcp_server.call('say', {'text': 'hello'})
    assert res['content'][0]['text'] == 'sent #1'
    assert calls == ['hello']


def test_annotation_tools_route_to_the_window(monkeypatch):
    from studio import room
    calls = []

    class FakeClient:
        def post(self, path, body):
            calls.append(('post', path, body))
            return {'ok': True, 'annotation': {'id': 'a-1'}}

        def get(self, path):
            calls.append(('get', path))
            return {'ok': True}

    class FakeEngine:
        paths = object()

    monkeypatch.setattr(room, 'ensure_server',
                        lambda paths: (FakeClient(), False))
    monkeypatch.setattr(mcp_server, 'engine', lambda: FakeEngine())

    mcp_server.call('annotation', {'action': 'create', 'piece': 'song',
                                   'comment': 'x', 'start_tick': 0,
                                   'end_tick': 480})
    mcp_server.call('annotation', {'action': 'complete', 'id': 'a-1',
                                   'request_version': 1})
    mcp_server.call('list_annotations', {'piece': 'song'})
    mcp_server.call('annotation_context', {'piece': 'song'})
    assert calls == [
        ('post', '/api/annotations',
         {'piece': 'song', 'comment': 'x', 'start_tick': 0, 'end_tick': 480}),
        ('post', '/api/annotations/decision',
         {'id': 'a-1', 'request_version': 1, 'action': 'complete'}),
        ('get', '/api/annotations?piece=song'),
        ('get', '/api/annotations/context?piece=song'),
    ]
    with pytest.raises(ValueError, match='piece and comment'):
        mcp_server.call('annotation', {'action': 'create'})


def test_missing_required_argument_is_named():
    res = mcp_server.handle({'method': 'tools/call', 'id': 1,
                             'params': {'name': 'say', 'arguments': {}}})
    assert res['result']['isError'] is True
    assert res['result']['content'][0]['text'] == \
        "say: missing required argument 'text'"

    res = mcp_server.handle({'method': 'tools/call', 'id': 2,
                             'params': {'name': 'apply_op',
                                        'arguments': {'op': 'transpose'}}})
    assert res['result']['content'][0]['text'] == \
        "apply_op: missing required argument 'piece'"


def test_conflict_is_structured(monkeypatch):
    from studio.engine import ConflictError

    class FakeEngine:
        def patch(self, *args, **kwargs):
            raise ConflictError('song.mid changed on disk')

    monkeypatch.setattr(mcp_server, 'engine', lambda: FakeEngine())
    res = mcp_server.handle({'method': 'tools/call', 'id': 3,
                             'params': {'name': 'save_patch',
                                        'arguments': {'piece': 'song',
                                                      'patch': {},
                                                      'base': 'old'}}})
    assert res['result']['isError'] is True
    assert json.loads(res['result']['content'][0]['text']) == {
        'error': 'conflict', 'tool': 'save_patch', 'argument': 'base',
        'detail': 'song.mid changed on disk'}


def test_http_error_is_closed(monkeypatch):
    closed = []

    class FakeHTTPError(urllib.error.HTTPError):
        def close(self):
            closed.append(True)
            super().close()

    err = FakeHTTPError('http://x/api', 409, 'Conflict', {},
                        io.BytesIO(b'{"detail": "stale base"}'))

    class FakeEngine:
        def patch(self, *args, **kwargs):
            raise err

    monkeypatch.setattr(mcp_server, 'engine', lambda: FakeEngine())
    res = mcp_server.handle({'method': 'tools/call', 'id': 4,
                             'params': {'name': 'save_patch',
                                        'arguments': {'piece': 'song',
                                                      'patch': {}}}})
    assert res['result']['content'][0]['text'] == 'ERROR: stale base'
    assert closed == [True]


def test_stale_base_is_refused_and_source_is_kept(eng, tmp_path):
    """A stale base must fail loudly instead of overwriting a newer edit."""
    import hashlib

    from studio import engine as engine_module

    doc, base = eng.snapshot('song')
    assert base == hashlib.sha256((tmp_path / 'song.mid').read_bytes()).hexdigest()

    note = [{'track': 0, 'start_tick': 0, 'duration_ticks': 480,
             'pitch': 64, 'velocity': 80}]
    assert eng.add_notes('song', note, base=base)['ok'] is True

    # The human saves over the source; the token the agent holds is now stale.
    import mido
    newer = mido.MidiFile(ticks_per_beat=480)
    meta = mido.MidiTrack()
    newer.tracks.append(meta)
    meta.append(mido.MetaMessage('set_tempo', tempo=400000, time=0))
    track = mido.MidiTrack()
    newer.tracks.append(track)
    track.append(mido.Message('note_on', note=72, velocity=100, time=0))
    track.append(mido.Message('note_off', note=72, velocity=0, time=960))
    newer.save(str(tmp_path / 'song.mid'))
    eng.reload()

    with pytest.raises(engine_module.ConflictError):
        eng.add_notes('song', [{'track': 0, 'start_tick': 0,
                               'duration_ticks': 480, 'pitch': 65,
                               'velocity': 80}], base=base)

    # A write without a base stays possible, so scripts keep working.
    assert eng.add_notes('song', note)['ok'] is True


def test_conflict_class_is_shared_with_the_http_server():
    from studio import engine as engine_module
    from studio import server as server_module

    # Two same-named classes would make every isinstance() check silently
    # miss, so the server must reuse the engine's exception outright.
    assert server_module.ConflictError is engine_module.ConflictError


def test_snapshot_hashes_the_bytes_it_parsed(eng, tmp_path):
    import hashlib

    doc, base = eng.snapshot('song')
    raw = (tmp_path / 'song.mid').read_bytes()
    assert base == hashlib.sha256(raw).hexdigest()
    assert doc['tpb'] == 480
    assert eng.revision('song') == base
