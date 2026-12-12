"""MCP stdio server — the "agent -> tool" half.

Scope note: MCP is request/response from the agent outward. It cannot push a
window open, and it has no path for the human to speak unprompted. That is why
this server pairs with the long-poll mailbox: tools here cover acting, and
`listen` covers hearing.

Wire it into a host with a stdio entry that runs:
    <python> -m studio.cli mcp --root <your music folder>
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.parse

from . import __version__
from .collaboration import NOTE_RANGES
from .config import resolve

PROTOCOL = '2025-06-18'
SERVER = {'name': 'aimusic-studio', 'version': __version__}

_ENGINE = None


def engine():
    global _ENGINE
    if _ENGINE is None:
        from .engine import Engine
        _ENGINE = Engine(resolve(None))
    return _ENGINE


def _proposal_schema():
    # Keep the wire vocabulary discoverable even in hosts that omit descriptions.
    def rows(required, fields):
        return {'type': 'array', 'items': {'type': 'object', 'required': required,
                                           'properties': fields, 'additionalProperties': False}}

    note = {field: {'type': 'integer', 'minimum': low, 'maximum': high}
            for field, (low, high) in NOTE_RANGES.items()}
    update = {k: v for k, v in note.items() if k not in ('track', 'channel')}
    return {'type': 'object', 'additionalProperties': False, 'minProperties': 1,
            'properties': {
                'updates': rows(['id'], {'id': {'type': 'string'}, **update}),
                'adds': rows(['track', 'pitch', 'start_tick', 'duration_ticks', 'velocity'], note),
                'deletes': {'type': 'array', 'items': {'type': 'string'}},
                'track_edits': {'type': 'array', 'items': {'type': 'object'},
                                'description': 'index plus name, program, channel, volume or pan'},
                'cc_edits': {'type': 'array', 'items': {'type': 'object'},
                             'description': 'index, controller (0..127 or PB), points array'},
                'meta_edits': {'type': 'object', 'description': 'Arrays for tempo, '
                               'time_signatures, markers or key_signatures'},
            }}


TOOLS = [
    {'name': 'open_window',
     'description': 'Open (or reuse) the music window and bring the browser to it. '
                    'Call this before discussing a score with the user.',
     'inputSchema': {'type': 'object', 'properties': {
         'say': {'type': 'string', 'description': 'optional first message'},
         'no_browser': {'type': 'boolean'}}}},
    {'name': 'say',
     'description': 'Post a message into the window chat pane (the human sees it).',
     'inputSchema': {'type': 'object', 'required': ['text'],
                     'properties': {'text': {'type': 'string'}}}},
    {'name': 'listen',
     'description': 'Block until the human says something in the window, then return '
                    'it. If they used "send with selection", payload carries the full '
                    'note list. Returns {"timed_out": true} when nothing arrives.',
     'inputSchema': {'type': 'object', 'properties': {
         'wait': {'type': 'number', 'description': 'seconds, default 30, max 55'},
         'since': {'type': 'integer'}}}},
    {'name': 'show_piece',
     'description': 'Tell the window to display a specific piece.',
     'inputSchema': {'type': 'object', 'required': ['piece'],
                     'properties': {'piece': {'type': 'string'}}}},
    {'name': 'list_pieces',
     'description': 'List every piece in the library (id, title, has_audio).',
     'inputSchema': {'type': 'object', 'properties': {}}},
    {'name': 'get_piece',
     'description': 'Tracks, instruments, note counts, duration and warnings of one '
                    'piece. Start here before editing.',
     'inputSchema': {'type': 'object', 'required': ['piece'],
                     'properties': {'piece': {'type': 'string'}}}},
    {'name': 'read_notes',
     'description': 'List notes (absolute ticks) filtered by track index, GM program, '
                    'GM category, name substring, pitch range, tick range or velocity '
                    'range. Includes piece and revision for propose_patch; use returned ids for apply_op / delete_notes.',
     'inputSchema': {'type': 'object', 'required': ['piece'], 'properties': {
         'piece': {'type': 'string'},
         'filters': {'type': 'object', 'properties': {
             'tracks': {'type': 'array', 'items': {'type': 'integer'}},
             'programs': {'type': 'array', 'items': {'type': 'integer'}},
             'categories': {'type': 'array', 'items': {'type': 'string'}},
             'name_contains': {'type': 'string'},
             'pitch_lo': {'type': 'integer'}, 'pitch_hi': {'type': 'integer'},
             'tick_lo': {'type': 'integer'}, 'tick_hi': {'type': 'integer'},
             'vel_lo': {'type': 'integer'}, 'vel_hi': {'type': 'integer'}}}}}},
    {'name': 'propose_patch',
     'description': 'Suggest note changes for the human to A/B audition and accept in Studio. '
                    'Use piece and base from read_notes; no new MIDI until accepted. '
                    'Give a musical summary. Patch supports note updates/adds/deletes, '
                    'track_edits, cc_edits and meta_edits.',
     'inputSchema': {'type': 'object', 'required': ['piece', 'base', 'summary', 'patch'],
                     'properties': {'piece': {'type': 'string'}, 'base': {'type': 'string'},
                                    'summary': {'type': 'string', 'minLength': 1, 'maxLength': 500},
                                    'patch': _proposal_schema()}}},
    {'name': 'bind_sample',
     'description': 'Bind an audio sample to one note (project sidecar). source is a path '
                    'relative to the music root and must be wav/mp3/ogg/flac/m4a. '
                    'gain 0..2, pitch_shift_semitones -24..24, offset_sec seconds, loop bool.',
     'inputSchema': {'type': 'object', 'required': ['piece', 'note_id', 'source'],
                     'properties': {'piece': {'type': 'string'},
                                    'note_id': {'type': 'string'},
                                    'source': {'type': 'string'},
                                    'gain': {'type': 'number'},
                                    'pitch_shift_semitones': {'type': 'integer'},
                                    'offset_sec': {'type': 'number'},
                                    'loop': {'type': 'boolean'}}}},
    {'name': 'list_sample_bindings',
     'description': 'List note-keyed sample bindings for a piece, each with an audio URL.',
     'inputSchema': {'type': 'object', 'required': ['piece'],
                     'properties': {'piece': {'type': 'string'}}}},
    {'name': 'unbind_sample',
     'description': 'Remove the sample binding for one note (idempotent).',
     'inputSchema': {'type': 'object', 'required': ['piece', 'note_id'],
                     'properties': {'piece': {'type': 'string'},
                                    'note_id': {'type': 'string'}}}},
    {'name': 'bind_track_sample',
     'description': 'Bind one audio sample to a whole track (note pitch relative to root_pitch).',
     'inputSchema': {'type': 'object', 'required': ['piece', 'track', 'source'],
                     'properties': {'piece': {'type': 'string'},
                                    'track': {'type': 'integer'},
                                    'source': {'type': 'string'},
                                    'gain': {'type': 'number'},
                                    'root_pitch': {'type': 'integer'},
                                    'loop': {'type': 'boolean'}}}},
    {'name': 'list_track_samples',
     'description': 'List track-keyed sample bindings for a piece.',
     'inputSchema': {'type': 'object', 'required': ['piece'],
                     'properties': {'piece': {'type': 'string'}}}},
    {'name': 'unbind_track_sample',
     'description': 'Remove the sample binding for one track (idempotent).',
     'inputSchema': {'type': 'object', 'required': ['piece', 'track'],
                     'properties': {'piece': {'type': 'string'},
                                    'track': {'type': 'integer'}}}},
    {'name': 'sample_info',
     'description': 'Metadata for a sample under the music root (bytes, extension; WAV rate/channels/'
                    'duration). Use this when you cannot hear audio: reason from facts, let the human audition.',
     'inputSchema': {'type': 'object', 'required': ['source'],
                     'properties': {'source': {'type': 'string'}}}},
    {'name': 'proposal_status',
     'description': 'Read a proposal decision. If accepted, piece_id is the new editable version.',
     'inputSchema': {'type': 'object', 'required': ['id'],
                     'properties': {'id': {'type': 'string'}}}},
    {'name': 'list_ops',
     'description': 'Every transform this tool can run, with a one-line help.',
     'inputSchema': {'type': 'object', 'properties': {}}},
    {'name': 'list_instruments',
     'description': 'GM programs (0-127) with category, plus GM drum keys.',
     'inputSchema': {'type': 'object', 'properties': {
         'search': {'type': 'string'}}}},
    {'name': 'apply_op',
     'description': 'Directly save a transformed copy; source is untouched. Prefer propose_patch '
                    'for user review unless immediate saving was explicitly requested. Example: op=transpose, '
                    'params={"semitones":2}, filters={"categories":["Strings"]}.',
     'inputSchema': {'type': 'object', 'required': ['piece', 'op'], 'properties': {
         'piece': {'type': 'string'},
         'op': {'type': 'string'},
         'params': {'type': 'object'},
         'filters': {'type': 'object'},
         'out': {'type': 'string', 'description': 'optional absolute output path'},
         'base': {'type': 'string', 'description': 'optional optimistic lock: the '
                  "'base' from read_notes, or the mtime:size revision. Stale => error "
                  'instead of overwriting a newer edit'},
}}},
    {'name': 'add_notes',
     'description': 'Add notes (absolute ticks) and write a NEW midi file. '
                    'notes: [{"track","start_tick","duration_ticks","pitch",'
                    '"velocity","channel"?}]',
     'inputSchema': {'type': 'object', 'required': ['piece', 'notes'], 'properties': {
         'piece': {'type': 'string'},
         'notes': {'type': 'array', 'items': {'type': 'object'}},
         'out': {'type': 'string'},
         'base': {'type': 'string', 'description': 'optional optimistic lock: the '
                  "'base' from read_notes, or the mtime:size revision. Stale => error "
                  'instead of overwriting a newer edit'},
}}},
    {'name': 'delete_notes',
     'description': 'Delete notes by id and write a NEW midi file.',
     'inputSchema': {'type': 'object', 'required': ['piece', 'ids'], 'properties': {
         'piece': {'type': 'string'},
         'ids': {'type': 'array', 'items': {'type': 'string'}},
         'out': {'type': 'string'},
         'base': {'type': 'string', 'description': 'optional optimistic lock: the '
                  "'base' from read_notes, or the mtime:size revision. Stale => error "
                  'instead of overwriting a newer edit'},
}}},
    {'name': 'set_track',
     'description': 'Rename a track or change its GM program / channel / volume / pan, '
                    'writing a NEW midi file.',
     'inputSchema': {'type': 'object', 'required': ['piece', 'index'], 'properties': {
         'piece': {'type': 'string'},
         'index': {'type': 'integer'},
         'name': {'type': 'string'},
         'program': {'type': 'integer'},
         'channel': {'type': 'integer'},
         'volume': {'type': 'integer'},
         'pan': {'type': 'integer'},
         'out': {'type': 'string'},
         'base': {'type': 'string', 'description': 'optional optimistic lock: the '
                  "'base' from read_notes, or the mtime:size revision. Stale => error "
                  'instead of overwriting a newer edit'},
}}},
    {'name': 'save_patch',
     'description': 'Low-level: apply {updates, deletes, adds, track_edits} to a piece '
                    'and write a NEW midi file. Unknown ids are rejected as a whole, so '
                    'a partial file is never written.',
     'inputSchema': {'type': 'object', 'required': ['piece', 'patch'], 'properties': {
         'piece': {'type': 'string'},
         'patch': {'type': 'object'},
         'out': {'type': 'string'},
         'base': {'type': 'string', 'description': 'optional optimistic lock: the '
                  "'base' from read_notes, or the mtime:size revision. Stale => error "
                  'instead of overwriting a newer edit'},
}}},
    {'name': 'read_selection',
     'description': "Read the human's most recent selection (per-note track, pitch, "
                    'start, duration, velocity).',
     'inputSchema': {'type': 'object', 'properties': {}}},
    {'name': 'read_pending_edits',
     'description': "Read what the human changed INSIDE the window and not yet saved. "
                    'This is the main way you learn about human edits without them typing.',
     'inputSchema': {'type': 'object', 'properties': {}}},
    {'name': 'offset',
     'description': 'Estimate the audio <-> MIDI time offset for a piece (seconds). '
                    'Positive means the audio starts that much later than the MIDI.',
     'inputSchema': {'type': 'object', 'required': ['piece'], 'properties': {
         'piece': {'type': 'string'}, 'force': {'type': 'boolean'},
         'base': {'type': 'string', 'description': 'optional optimistic lock: the '
                  "'base' from read_notes, or the mtime:size revision. Stale => error "
                  'instead of overwriting a newer edit'},
}}},
    {'name': 'quick_preview',
     'description': 'Render the current MIDI to a preview WAV (seconds, not a master).',
     'inputSchema': {'type': 'object', 'required': ['piece'], 'properties': {
         'piece': {'type': 'string'}}}},
    {'name': 'set_cc',
     'description': 'Replace one controller lane (CC 0-127 or "PB" pitch bend) '
                    'on a track and write a NEW midi file. points: [[tick, value], ...]',
     'inputSchema': {'type': 'object', 'required': ['piece', 'track', 'controller',
                                                    'points'],
                     'properties': {'piece': {'type': 'string'},
                                    'track': {'type': 'integer'},
                                    'controller': {'type': 'string'},
                                    'points': {'type': 'array'},
                                    'out': {'type': 'string'},
         'base': {'type': 'string', 'description': 'optional optimistic lock: the '
                  "'base' from read_notes, or the mtime:size revision. Stale => error "
                  'instead of overwriting a newer edit'},
}}},
    {'name': 'edit_meta',
     'description': 'Replace the file-wide tempo map, time signatures or markers and '
                    'write a NEW midi file. Each family you pass replaces ALL of that '
                    'event type (pass the complete list you want).',
     'inputSchema': {'type': 'object', 'required': ['piece'], 'properties': {
         'piece': {'type': 'string'},
         'tempo': {'type': 'array', 'items': {'type': 'object'},
                   'description': '[{tick, bpm}]'},
         'time_signatures': {'type': 'array', 'items': {'type': 'object'},
                             'description': '[{tick, numerator, denominator}]'},
         'markers': {'type': 'array', 'items': {'type': 'object'},
                     'description': '[{tick, text}]'},
         'out': {'type': 'string'},
         'base': {'type': 'string', 'description': 'optional optimistic lock: the '
                  "'base' from read_notes, or the mtime:size revision. Stale => error "
                  'instead of overwriting a newer edit'},
}}},
    {'name': 'history',
     'description': 'Saved-version history of a piece (timestamp, counts, piece id).',
     'inputSchema': {'type': 'object', 'required': ['piece'],
                     'properties': {'piece': {'type': 'string'}}}},
    {'name': 'render_stems',
     'description': 'Render one WAV per note-bearing track plus a mixdown (needs '
                    'FluidSynth + soundfont). Returns file paths.',
     'inputSchema': {'type': 'object', 'required': ['piece'], 'properties': {
         'piece': {'type': 'string'},
         'mute': {'type': 'array', 'items': {'type': 'integer'}},
         'solo': {'type': 'array', 'items': {'type': 'integer'}}}}},
]


# MCP annotations: what a host may show or gate before calling the tool.
_READ = {'readOnlyHint': True, 'destructiveHint': False,
         'idempotentHint': True, 'openWorldHint': False}
_READ_ROOM = {**_READ, 'openWorldHint': True}
_WINDOW = {'readOnlyHint': False, 'destructiveHint': False,
           'idempotentHint': True, 'openWorldHint': True}
_CHAT = {'readOnlyHint': False, 'destructiveHint': False,
         'idempotentHint': False, 'openWorldHint': True}
_WRITE = {'readOnlyHint': False, 'destructiveHint': True,
          'idempotentHint': False, 'openWorldHint': False}

# Tool -> hint. Every tool needs a complete hint dict: a host decides what to
# show or gate before it calls, and a missing hint means it must ask.
_TOOL_HINTS = {
    'open_window': _WINDOW,
    'say': _CHAT,
    'listen': _READ_ROOM,
    'show_piece': _CHAT,
    'list_pieces': _READ,
    'get_piece': _READ,
    'read_notes': _READ,
    'propose_patch': _CHAT,
    'bind_sample': _WRITE,
    'list_sample_bindings': _READ,
    'unbind_sample': _WRITE,
    'bind_track_sample': _WRITE,
    'list_track_samples': _READ,
    'unbind_track_sample': _WRITE,
    'sample_info': _READ,
    'proposal_status': _READ_ROOM,
    'list_ops': _READ,
    'list_instruments': _READ,
    'apply_op': _WRITE,
    'add_notes': _WRITE,
    'delete_notes': _WRITE,
    'set_track': _WRITE,
    'save_patch': _WRITE,
    'read_selection': _READ,
    'read_pending_edits': _READ_ROOM,
    'offset': _WRITE,
    'quick_preview': _WRITE,
    'set_cc': _WRITE,
    'edit_meta': _WRITE,
    'history': _READ,
    'render_stems': _WRITE,
    'analyze': _READ,
    'run_tests': _READ,
    'annotation': _WRITE,
    'list_annotations': _READ,
    'annotation_context': _READ,
}

TOOLS.extend([
    {'name': 'analyze',
     'description': 'Objective music metrics for a piece: note/pitch counts, pitch '
                    'range, scale fit, entropy, empty beat/measure rates, polyphony '
                    'and groove consistency. Drums are excluded. Read-only.',
     'inputSchema': {'type': 'object', 'required': ['piece'], 'properties': {
         'piece': {'type': 'string'},
         'measure_ticks': {'type': 'integer', 'minimum': 1,
                           'description': 'ticks per measure (default: from the '
                                          'first time signature, else 4 beats)'},
         'root': {'type': 'integer', 'minimum': 0, 'maximum': 11,
                  'description': 'key root pitch class for pitch_in_scale_rate, C=0'},
         'mode': {'type': 'string', 'enum': ['major', 'minor'],
                  'description': 'scale mode for pitch_in_scale_rate (default major)'}}}},
    {'name': 'run_tests',
     'description': 'Run declarative song assertions against a piece: '
                    'assert <metric> <op> <number>, assert no_overlap, '
                    'assert key is C major. Returns one {line, ok, detail, value} row '
                    'per assertion plus a summary. Read-only: writes no file. Give '
                    'script (text) or script_path (UTF-8 file); script wins if both.',
     'inputSchema': {'type': 'object', 'required': ['piece'], 'properties': {
         'piece': {'type': 'string'},
         'script': {'type': 'string',
                    'description': 'assertions, one per line; # starts a comment'},
         'script_path': {'type': 'string', 'minLength': 1,
                         'description': 'UTF-8 file holding the assertions '
                                        '(max 64 KiB)'}},
         'anyOf': [{'required': ['script']}, {'required': ['script_path']}]}},
    {'name': 'annotation',
     'description': 'Create or update a musical marker, or complete/dismiss one. A '
                    'marker carries the human selection plus musical context (key, '
                    'chords, bar/beat, pitch/velocity stats) so you do not re-derive it. '
                    'create: piece + comment (+ note_ids/start_tick/end_tick/track/'
                    'time_space). update: id + piece (+ fields). complete: id + '
                    'request_version you read. dismiss: id.',
     'inputSchema': {'type': 'object', 'required': ['action'], 'properties': {
         'action': {'type': 'string',
                    'enum': ['create', 'update', 'complete', 'dismiss'],
                    'description': 'create/update a marker, or complete/dismiss it'},
         'piece': {'type': 'string', 'minLength': 1},
         'id': {'type': 'string', 'minLength': 1},
         'comment': {'type': 'string', 'maxLength': 4000},
         'note_ids': {'type': 'array', 'items': {'type': 'string'}, 'maxItems': 10000},
         'start_tick': {'type': 'integer', 'minimum': 0},
         'end_tick': {'type': 'integer', 'minimum': 0},
         'track': {'type': 'integer', 'minimum': 0},
         'time_space': {'type': 'string',
                        'enum': ['project', 'source', 'object', 'none']},
         'request_version': {'type': 'integer', 'minimum': 1},
         'note': {'type': 'string', 'maxLength': 4000}}}},
    {'name': 'list_annotations',
     'description': 'List markers for a piece, optionally filtered by status. Read-only.',
     'inputSchema': {'type': 'object', 'required': ['piece'], 'properties': {
         'piece': {'type': 'string', 'minLength': 1},
         'status': {'type': 'string',
                    'enum': ['pending', 'completed', 'dismissed']}}}},
    {'name': 'annotation_context',
     'description': 'Compact pending-marker context for a piece (24 KiB budget; '
                    'complete=false means details were dropped, read markers one by one). '
                    'Read-only.',
     'inputSchema': {'type': 'object', 'required': ['piece'], 'properties': {
         'piece': {'type': 'string', 'minLength': 1}}}},
])

for _tool_spec in TOOLS:
    _tool_spec['annotations'] = _TOOL_HINTS[_tool_spec['name']]

TOOL_BY_NAME = {tool['name']: tool for tool in TOOLS}


class MissingArgument(ValueError):
    """A required tool argument was not supplied."""

    def __init__(self, tool: str, argument: str):
        self.tool, self.argument = tool, argument
        super().__init__(f"{tool}: missing required argument '{argument}'")


class UnknownTool(LookupError):
    """The host called a name that is not in the tool table."""

    def __init__(self, name):
        self.name = name
        super().__init__(f'unknown tool: {name}')


def _require_args(name: str, args) -> None:
    if not isinstance(args, dict):
        raise ValueError(f'{name}: arguments must be an object')
    for key in TOOL_BY_NAME[name]['inputSchema'].get('required', ()):
        if args.get(key) is None:
            raise MissingArgument(name, key)


def _text(s: str) -> dict:
    return {'content': [{'type': 'text', 'text': s}]}


def _j(obj) -> dict:
    return _text(json.dumps(obj, ensure_ascii=False, indent=1))


def _room_piece(client, key):
    try:
        return client.get('/api/piece/' + urllib.parse.quote(key, safe=''))
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        error.close()
    # Preserve the historic title/stem convenience and support files opened
    # from outside the library, which the standalone Engine cannot discover.
    rows = client.get('/api/pieces')
    match = next((p for p in rows if p['title'] == key
                  or p.get('stem') == key
                  or p['id'].rsplit('/', 1)[-1] == key), None)
    if match is None:
        raise KeyError(f'unknown piece: {key}')
    return client.get('/api/piece/' + urllib.parse.quote(match['id'], safe=''))


class _LazyClient:
    """Start the HTTP window only when a tool actually needs it.

    Reading a score must not spawn a server or a browser as a side effect, so
    engine-only tools never touch this proxy.
    """

    def __init__(self, eng):
        self._eng = eng
        self._client = None

    def _ensure(self):
        if self._client is None:
            from . import room
            self._client, _ = room.ensure_server(self._eng.paths)
        return self._client

    def get(self, *args, **kwargs):
        return self._ensure().get(*args, **kwargs)

    def post(self, *args, **kwargs):
        return self._ensure().post(*args, **kwargs)

    def say(self, *args, **kwargs):
        return self._ensure().say(*args, **kwargs)

    def listen(self, *args, **kwargs):
        return self._ensure().listen(*args, **kwargs)


def call(name: str, args: dict) -> dict:
    from . import room
    if name not in TOOL_BY_NAME:
        # Never reach an engine or a server for a name we do not ship.
        raise UnknownTool(name)
    _require_args(name, args)
    eng = engine()

    if name == 'open_window':
        url, fresh, client = room.open_window(
            eng.paths, say=args.get('say'), browser=not args.get('no_browser'))
        return _j({'url': url, 'fresh': fresh, 'pieces': len(eng.pieces)})

    # Engine-only tools answer without a window: reading a score must not
    # start an HTTP server (or a browser) as a side effect.
    if name == 'analyze':
        return _j(eng.analyze(args['piece'],
                              measure_ticks=args.get('measure_ticks'),
                              root=args.get('root'),
                              mode=args.get('mode') or 'major'))

    if name == 'run_tests':
        from . import song_tests
        script = args.get('script')
        if script is None:
            script = song_tests.load_script(args['script_path'])
        res = eng.run_tests(args['piece'], script)
        if res['summary']['total'] == 0:
            raise song_tests.SongTestError('script is empty')
        return _j(res)

    client = _LazyClient(eng)

    if name == 'say':
        m = client.say(args['text'])
        return _text(f'sent #{m["seq"]}')

    if name == 'listen':
        wait = min(55.0, float(args.get('wait') or 30))
        msgs, _ = client.listen(wait=wait, since=args.get('since'))
        if not msgs:
            return _j({'timed_out': True})
        return _j(msgs)

    if name == 'show_piece':
        client.say(f'show {args["piece"]}', kind='note',
                   payload={'show': args['piece']})
        return _text('asked the window to switch')

    if name == 'list_pieces':
        return _j(client.get('/api/pieces'))

    if name == 'get_piece':
        from .engine import summarize
        doc = _room_piece(client, args['piece'])
        return _j(summarize(doc, doc['id'], doc['title'], doc['has_audio']))

    if name == 'read_notes':
        from . import ops
        doc = _room_piece(client, args['piece'])
        notes = ops.select(doc, **(args.get('filters') or {}))
        return _j({'piece': doc['id'], 'base': doc['proposal_rev'], 'tpb': doc['tpb'],
                   'count': len(notes), 'notes': notes})

    if name == 'propose_patch':
        return _j(client.post('/api/proposals', args)['proposal'])

    if name == 'bind_sample':
        body = {k: args[k] for k in ('piece', 'note_id', 'source', 'gain',
                                     'pitch_shift_semitones', 'offset_sec', 'loop')
                if k in args}
        return _j(client.post('/api/sample-bindings', body)['binding'])

    if name == 'list_sample_bindings':
        pid = urllib.parse.quote(args['piece'], safe='')
        return _j(client.get('/api/sample-bindings?piece=' + pid))

    if name == 'unbind_sample':
        return _j(client.post('/api/sample-bindings', {
            'piece': args['piece'], 'note_id': args['note_id'], 'remove': True}))
    if name == 'bind_track_sample':
        body = {k: args[k] for k in ('piece', 'track', 'source', 'gain',
                                     'root_pitch', 'loop') if k in args}
        return _j(client.post('/api/track-samples', body)['binding'])

    if name == 'list_track_samples':
        pid = urllib.parse.quote(args['piece'], safe='')
        return _j(client.get('/api/track-samples?piece=' + pid))

    if name == 'unbind_track_sample':
        return _j(client.post('/api/track-samples', {
            'piece': args['piece'], 'track': args['track'], 'remove': True}))
    if name == 'sample_info':
        src = urllib.parse.quote(args['source'], safe='')
        return _j(client.get('/api/sample-info?source=' + src))
    if name == 'proposal_status':
        uid = urllib.parse.quote(args['id'], safe='')
        return _j(client.get('/api/proposals?id=' + uid)['proposal'])

    if name == 'list_ops':
        from . import transform
        return _j([{'name': k, 'help': v} for k, v in sorted(transform.OPS.items())])

    if name == 'list_instruments':
        from . import instruments
        q = (args.get('search') or '').lower()
        rows = []
        for i, nm in enumerate(instruments.GM_PROGRAMS):
            if q and q not in nm.lower() and q not in instruments.program_category(i).lower():
                continue
            rows.append({'program': i, 'name': nm,
                         'category': instruments.program_category(i)})
        return _j({'programs': rows, 'drums': instruments.DRUM_NAMES})

    if name == 'apply_op':
        res = eng.transform(args['piece'], args['op'], args.get('params') or {},
                            args.get('filters') or {}, out=args.get('out'),
                            base=args.get('base'))
        return _j(res)

    if name == 'add_notes':
        return _j(eng.add_notes(args['piece'], args['notes'], out=args.get('out'),
                                base=args.get('base')))

    if name == 'delete_notes':
        return _j(eng.delete_notes(args['piece'], args['ids'], out=args.get('out'),
                                   base=args.get('base')))

    if name == 'set_track':
        meta = {k: args[k] for k in ('name', 'program', 'channel', 'volume', 'pan')
                if k in args}
        return _j(eng.set_track(args['piece'], args['index'],
                                out=args.get('out'), base=args.get('base'),
                                **meta))

    if name == 'save_patch':
        return _j(eng.patch(args['piece'], args['patch'], out=args.get('out'),
                            base=args.get('base')))

    if name == 'read_selection':
        files = sorted(eng.paths.outbox.glob('*__sel_*.json'),
                       key=lambda p: p.stat().st_mtime)
        if not files:
            return _text('the human has not selected anything yet')
        return _text(files[-1].read_text(encoding='utf-8'))

    if name == 'read_pending_edits':
        res = client.get('/api/pending_edits')
        if not res.get('edits'):
            return _text('no unsaved edits in the window right now')
        return _j(res)

    if name == 'set_cc':
        return _j(eng.set_cc(args['piece'], args['track'], args['controller'],
                             args['points'], out=args.get('out'),
                             base=args.get('base')))

    if name == 'edit_meta':
        meta = {}
        for key in ('tempo', 'time_signatures', 'markers'):
            if args.get(key):
                meta[key] = args[key]
        if not meta:
            return _text('give at least one of tempo / time_signatures / markers')
        return _j(eng.edit_meta(args['piece'], meta, out=args.get('out'),
                                base=args.get('base')))

    if name == 'history':
        return _j(eng.history(args['piece']))

    if name == 'render_stems':
        return _j(eng.stems(args['piece'], mute=args.get('mute') or [],
                            solo=args.get('solo')))

    if name == 'offset':
        return _j(eng.offset(args['piece'], force=bool(args.get('force')),
                             base=args.get('base')))

    if name == 'quick_preview':
        p = eng.find(args['piece'])
        from .render import available, render
        if not available(eng.paths.fluidsynth, eng.paths.soundfont):
            return _text('preview unavailable: no soundfont / synth configured')
        out = eng.paths.previews / (p.title + '.wav')
        ok, dt, msg = render(p.midi, out, eng.paths.soundfont, eng.paths.fluidsynth)
        return _j({'ok': ok, 'seconds': round(dt, 1), 'detail': msg,
                   'path': str(out)})

    if name == 'annotation':
        action = args['action']
        if action in ('create', 'update'):
            body = {k: args[k] for k in ('id', 'piece', 'comment', 'note_ids',
                                         'start_tick', 'end_tick', 'track',
                                         'time_space') if k in args}
            if action == 'create' and not {'piece', 'comment'} <= set(body):
                raise ValueError("annotation: 'create' needs piece and comment")
            if action == 'update' and not {'id', 'piece'} <= set(body):
                raise ValueError("annotation: 'update' needs id and piece")
            return _j(client.post('/api/annotations', body))
        if action in ('complete', 'dismiss'):
            if 'id' not in args:
                raise ValueError(f"annotation: '{action}' needs id")
            body = {k: args[k] for k in ('id', 'request_version', 'note')
                    if k in args}
            body['action'] = action
            return _j(client.post('/api/annotations/decision', body))
        raise ValueError(f'annotation: unknown action {action!r}')

    if name == 'list_annotations':
        query = 'piece=' + urllib.parse.quote(args['piece'], safe='')
        if args.get('status'):
            query += '&status=' + urllib.parse.quote(args['status'], safe='')
        return _j(client.get('/api/annotations?' + query))

    if name == 'annotation_context':
        return _j(client.get('/api/annotations/context?piece='
                             + urllib.parse.quote(args['piece'], safe='')))

    raise UnknownTool(name)


def _tool_error(rid, text: str) -> dict:
    return {'jsonrpc': '2.0', 'id': rid,
            'result': {**_text(text), 'isError': True}}


# Opt in explicitly so a future write tool cannot slip into review sessions.
REVIEW_TOOLS = frozenset({
    'open_window', 'say', 'listen', 'show_piece', 'list_pieces', 'get_piece',
    'read_notes', 'read_selection', 'read_pending_edits', 'propose_patch', 'proposal_status',
    'analyze', 'run_tests', 'list_ops', 'list_instruments', 'history', 'list_annotations',
    'annotation_context', 'list_sample_bindings', 'list_track_samples', 'sample_info',
})


def handle(req: dict, *, review_only=False):
    method, rid = req.get('method'), req.get('id')
    params = req.get('params') if isinstance(req.get('params'), dict) else {}

    if method in ('notifications/initialized', 'notifications/cancelled'):
        return None
    if method == 'initialize':
        return {'jsonrpc': '2.0', 'id': rid, 'result': {
            'protocolVersion': params.get('protocolVersion') or PROTOCOL,
            'capabilities': {'tools': {'listChanged': False}},
            'serverInfo': SERVER,
            'instructions': 'Music window. open_window first, say() to speak, '
                            'listen() to hear the human. get_piece -> read_notes -> '
                            'propose_patch for co-writing, proposal_status for the decision. '
                            'Use the accepted piece_id for the next read. On rejection stop. '
                            + ('Review only. Direct writes are disabled.' if review_only else
                               'Prefer proposals unless explicitly asked to save a copy.')}}
    if method == 'ping':
        return {'jsonrpc': '2.0', 'id': rid, 'result': {}}
    if method == 'tools/list':
        visible = [t for t in TOOLS if t['name'] in REVIEW_TOOLS] if review_only else TOOLS
        return {'jsonrpc': '2.0', 'id': rid, 'result': {'tools': visible}}
    if method == 'tools/call':
        name = params.get('name')
        if review_only and (not isinstance(name, str) or name not in REVIEW_TOOLS):
            return _tool_error(rid, 'Review only. Use read_notes and propose_patch for edits.')
        try:
            return {'jsonrpc': '2.0', 'id': rid,
                    'result': call(name, params.get('arguments') or {})}
        except MissingArgument as e:
            return _tool_error(rid, str(e))
        except UnknownTool as e:
            return _tool_error(rid, str(e))
        except urllib.error.HTTPError as e:
            try:
                payload = json.load(e)
                detail = payload.get('detail') or payload.get('error') or str(e)
            except (ValueError, AttributeError):
                detail = str(e)
            finally:
                # An unclosed HTTPError pins the socket until GC.
                e.close()
            if not isinstance(detail, str):
                detail = json.dumps(detail, ensure_ascii=False)
            return _tool_error(rid, f'ERROR: {detail}')
        except KeyError as e:
            detail = e.args[0] if e.args else str(e)
            return _tool_error(rid, f'ERROR: {detail}')
        except ValueError as e:
            return _tool_error(rid, f'ERROR: {e}')
        except Exception as e:                  # noqa: BLE001
            from .server import ConflictError
            if isinstance(e, ConflictError):
                return _tool_error(rid, json.dumps({
                    'error': 'conflict', 'tool': name, 'argument': 'base',
                    'detail': str(e)}, ensure_ascii=False))
            return _tool_error(rid, f'ERROR: {e}')
    return {'jsonrpc': '2.0', 'id': rid,
            'error': {'code': -32601, 'message': f'method not found: {method}'}}


def main(*, review_only=False):
    # MCP uses UTF-8 even when the Windows console uses a legacy code page.
    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = handle(req, review_only=review_only)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + '\n')
            sys.stdout.flush()
    return 0
