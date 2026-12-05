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
                    'Give a musical summary. Patch supports updates, adds and deletes.',
     'inputSchema': {'type': 'object', 'required': ['piece', 'base', 'summary', 'patch'],
                     'properties': {'piece': {'type': 'string'}, 'base': {'type': 'string'},
                                    'summary': {'type': 'string'}, 'patch': {'type': 'object'}}}},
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
         'out': {'type': 'string', 'description': 'optional absolute output path'}}}},
    {'name': 'add_notes',
     'description': 'Add notes (absolute ticks) and write a NEW midi file. '
                    'notes: [{"track","start_tick","duration_ticks","pitch",'
                    '"velocity","channel"?}]',
     'inputSchema': {'type': 'object', 'required': ['piece', 'notes'], 'properties': {
         'piece': {'type': 'string'},
         'notes': {'type': 'array', 'items': {'type': 'object'}},
         'out': {'type': 'string'}}}},
    {'name': 'delete_notes',
     'description': 'Delete notes by id and write a NEW midi file.',
     'inputSchema': {'type': 'object', 'required': ['piece', 'ids'], 'properties': {
         'piece': {'type': 'string'},
         'ids': {'type': 'array', 'items': {'type': 'string'}},
         'out': {'type': 'string'}}}},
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
         'out': {'type': 'string'}}}},
    {'name': 'save_patch',
     'description': 'Low-level: apply {updates, deletes, adds, track_edits} to a piece '
                    'and write a NEW midi file. Unknown ids are rejected as a whole, so '
                    'a partial file is never written.',
     'inputSchema': {'type': 'object', 'required': ['piece', 'patch'], 'properties': {
         'piece': {'type': 'string'},
         'patch': {'type': 'object'},
         'out': {'type': 'string'}}}},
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
         'piece': {'type': 'string'}, 'force': {'type': 'boolean'}}}},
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
                                    'out': {'type': 'string'}}}},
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
         'out': {'type': 'string'}}}},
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
];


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


def call(name: str, args: dict) -> dict:
    from . import room
    eng = engine()

    if name == 'open_window':
        url, fresh, client = room.open_window(
            eng.paths, say=args.get('say'), browser=not args.get('no_browser'))
        return _j({'url': url, 'fresh': fresh, 'pieces': len(eng.pieces)})

    client, _ = room.ensure_server(eng.paths)

    if name == 'say':
        m = client.say(args['text'])
        return _text(f'sent #{m["seq"]}')

    if name == 'listen':
        wait = min(55.0, float(args.get('wait') or 30))
        msgs, timed_out = client.listen(wait=wait, since=args.get('since'))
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
                            args.get('filters') or {}, out=args.get('out'))
        return _j(res)

    if name == 'add_notes':
        return _j(eng.add_notes(args['piece'], args['notes'], out=args.get('out')))

    if name == 'delete_notes':
        return _j(eng.delete_notes(args['piece'], args['ids'], out=args.get('out')))

    if name == 'set_track':
        meta = {k: args[k] for k in ('name', 'program', 'channel', 'volume', 'pan')
                if k in args}
        return _j(eng.set_track(args['piece'], args['index'],
                                out=args.get('out'), **meta))

    if name == 'save_patch':
        return _j(eng.patch(args['piece'], args['patch'], out=args.get('out')))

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
                             args['points'], out=args.get('out')))

    if name == 'edit_meta':
        meta = {}
        for key in ('tempo', 'time_signatures', 'markers'):
            if args.get(key):
                meta[key] = args[key]
        if not meta:
            return _text('give at least one of tempo / time_signatures / markers')
        return _j(eng.edit_meta(args['piece'], meta, out=args.get('out')))

    if name == 'history':
        return _j(eng.history(args['piece']))

    if name == 'render_stems':
        return _j(eng.stems(args['piece'], mute=args.get('mute') or [],
                            solo=args.get('solo')))

    if name == 'offset':
        return _j(eng.offset(args['piece'], force=bool(args.get('force'))))

    if name == 'quick_preview':
        p = eng.find(args['piece'])
        from .render import available, render
        if not available(eng.paths.fluidsynth, eng.paths.soundfont):
            return _text('preview unavailable: no soundfont / synth configured')
        out = eng.paths.previews / (p.title + '.wav')
        ok, dt, msg = render(p.midi, out, eng.paths.soundfont, eng.paths.fluidsynth)
        return _j({'ok': ok, 'seconds': round(dt, 1), 'detail': msg,
                   'path': str(out)})

    raise KeyError(f'unknown tool: {name}')


def handle(req: dict):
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
                            'Prefer proposals unless the user asks for an immediate saved copy.'}}
    if method == 'ping':
        return {'jsonrpc': '2.0', 'id': rid, 'result': {}}
    if method == 'tools/list':
        return {'jsonrpc': '2.0', 'id': rid, 'result': {'tools': TOOLS}}
    if method == 'tools/call':
        try:
            return {'jsonrpc': '2.0', 'id': rid,
                    'result': call(params.get('name'), params.get('arguments') or {})}
        except urllib.error.HTTPError as e:
            try:
                payload = json.load(e)
                detail = payload.get('detail') or payload.get('error') or str(e)
            except (ValueError, AttributeError):
                detail = str(e)
            return {'jsonrpc': '2.0', 'id': rid,
                    'result': {**_text(f'ERROR: {detail}'), 'isError': True}}
        except Exception as e:                  # noqa: BLE001
            return {'jsonrpc': '2.0', 'id': rid,
                    'result': {'content': [{'type': 'text', 'text': f'ERROR: {e}'}],
                               'isError': True}}
    return {'jsonrpc': '2.0', 'id': rid,
            'error': {'code': -32601, 'message': f'method not found: {method}'}}


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = handle(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + '\n')
            sys.stdout.flush()
    return 0
