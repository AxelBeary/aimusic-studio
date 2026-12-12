"""`aimusic-studio` — one entry point for humans and agents.

    aimusic-studio                      # open the window (auto-discovers music)
    aimusic-studio --root D:/music      # point at a library
    aimusic-studio --midi song.mid      # just this file
    aimusic-studio serve --port 8770    # headless server
    aimusic-studio say "have a listen"  # agent -> window
    aimusic-studio listen --wait 300    # block until the human says something
    aimusic-studio sel                  # read the human's current selection
    aimusic-studio pieces               # list what was discovered
    aimusic-studio mcp                  # run as an MCP stdio server
    aimusic-studio check                # self-diagnose the environment

Editing from the command line (the same engine the browser uses):

    aimusic-studio info song                       # tracks, instruments, counts
    aimusic-studio notes song --category Strings   # list notes as JSON
    aimusic-studio ops                             # every transform, one line each
    aimusic-studio apply song --op transpose --param semitones=2 --category Strings
    aimusic-studio apply song --op quantize --param grid_ticks=120 --track 0
    aimusic-studio add song --track 0 --pitch 60 --tick 960 --dur 480 --vel 100
    aimusic-studio delete song --ids 0:12,0:15
    aimusic-studio set-track song --index 0 --name Strings --program 48 --volume 90
    aimusic-studio offset song --force            # audio <-> MIDI alignment

Every write goes to a NEW file under `<data>/edits` unless --out says otherwise.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import threading
import time
from pathlib import Path
from uuid import uuid4

from . import __version__, library, ops
from .config import resolve


def _opt(args, name):
    return getattr(args, name, None) or None


def _pieces(args):
    paths = resolve(_opt(args, 'root'), _opt(args, 'soundfont'),
                    _opt(args, 'fluidsynth'))
    if _opt(args, 'midi'):
        return paths, library.single(Path(args.midi))
    return paths, library.discover(paths.root)


def _engine(args):
    from .engine import Engine
    paths = resolve(_opt(args, 'root'), _opt(args, 'soundfont'),
                    _opt(args, 'fluidsynth'))
    return Engine(paths)


def _params(pairs) -> dict:
    out = {}
    for p in pairs or []:
        if '=' not in p:
            raise SystemExit(f'--param needs k=v, got {p!r}')
        k, v = p.split('=', 1)
        try:
            out[k.strip()] = int(v)
            continue
        except ValueError:
            pass
        try:
            out[k.strip()] = float(v)
            continue
        except ValueError:
            pass
        if v.lower() in ('true', 'false'):
            out[k.strip()] = v.lower() == 'true'
        else:
            out[k.strip()] = v
    return out


def _filters(args) -> dict:
    f = {}
    for key, attr in (('tracks', 'track'), ('programs', 'program'),
                      ('categories', 'category')):
        vals = getattr(args, attr, None)
        if vals:
            f[key] = [int(x) if key != 'categories' else x
                      for x in str(vals).split(',') if x.strip()]
    for key in ('pitch_lo', 'pitch_hi', 'tick_lo', 'tick_hi', 'vel_lo', 'vel_hi'):
        v = getattr(args, key, None)
        if v is not None:
            f[key] = v
    if getattr(args, 'name_contains', None):
        f['name_contains'] = args.name_contains
    return f


# ────────────────────────── window / mailbox ──────────────────────────
def cmd_open(args):
    from . import room
    paths, pieces = _pieces(args)
    if not pieces:
        print(f'No .mid files under {paths.root}', file=sys.stderr)
        print('Pass --root <dir> or --midi <file.mid>', file=sys.stderr)
        return 2
    url, fresh, _ = room.open_window(
        paths, say=args.say, browser=not args.no_browser)
    print(f'Window ready: {url}')
    print(f'  {len(pieces)} piece(s) · {"new server" if fresh else "reused server"}')
    if not (paths.soundfont and paths.fluidsynth):
        print('  note: no soundfont/synth found — preview button will be disabled')
    if args.say:
        print(f'  said: {args.say}')
    return 0


def cmd_serve(args):
    from . import room, server
    paths, pieces = _pieces(args)

    def start_and_register():
        srv = server.serve(paths, pieces, host=args.host, port=args.port)
        port = srv.server_address[1]
        room.Client(port, paths, host=args.host).write_state(
            {'port': port, 'host': args.host, 'pid': os.getpid(),
             'opened_at': time.time(), 'instance_id': uuid4().hex},
            replace_instance=True)
        return srv, port

    locked_by_parent = os.environ.get('AIMUSIC_STARTUP_LOCK_HELD') == '1'
    if locked_by_parent:
        srv, port = start_and_register()
        print(f'http://{args.host}:{port}/')
        print(f'  root: {paths.root}')
        print(f'  {len(pieces)} piece(s)')
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            print('\nstopped')
        return 0

    # Keep the inter-process lock until the HTTP health endpoint answers. A
    # second manual serve cannot bind/register a separate in-memory room in the
    # small window between socket bind and serve_forever().
    with room._startup_lock(paths):
        existing = room.find_port(paths)
        if existing is not None:
            existing_client = room.Client(existing, paths)
            print(f'Studio already running for this library: http://{existing_client.host}:{existing}/')
            return 0
        srv, port = start_and_register()
        thread = threading.Thread(target=srv.serve_forever,
                                  name='studio-http', daemon=True)
        thread.start()
        deadline = time.monotonic() + 20
        while not room._alive(port, paths, host=args.host):
            if time.monotonic() >= deadline:
                srv.shutdown()
                thread.join(timeout=3)
                srv.server_close()
                raise SystemExit(f'Studio health check failed on port {port}')
            time.sleep(0.05)

    print(f'http://{args.host}:{port}/')
    print(f'  root: {paths.root}')
    print(f'  {len(pieces)} piece(s)')
    try:
        thread.join()
    except KeyboardInterrupt:
        srv.shutdown()
        thread.join(timeout=3)
        print('\nstopped')
    return 0

def _client(args):
    from . import room
    paths, _ = _pieces(args)
    return room, paths


def cmd_say(args):
    from . import room
    paths, _ = _pieces(args)
    client, _ = room.ensure_server(paths)
    m = client.say(args.text, frm=args.sender, kind=args.kind)
    print(f'sent #{m["seq"]}')
    return 0


def cmd_listen(args):
    room, paths = _client(args)
    client, _ = room.ensure_server(paths)
    deadline = time.time() + args.wait
    while True:
        remain = max(1.0, deadline - time.time())
        msgs, timed_out = client.listen(wait=remain)
        for m in msgs:
            print(json.dumps({'seq': m['seq'], 'from': m['from'],
                              'text': m['text'], 'kind': m['kind'],
                              'payload': m.get('payload')}, ensure_ascii=False))
        if msgs:
            return 0
        if timed_out or time.time() >= deadline:
            print(json.dumps({'timed_out': True}))
            return 2


def cmd_show(args):
    from . import room
    paths, _ = _pieces(args)
    client, _ = room.ensure_server(paths)
    client.say(f'show {args.piece}', kind='note', payload={'show': args.piece})
    print(f'asked the window to show {args.piece}')
    return 0


def cmd_sel(args):
    paths, _ = _pieces(args)
    files = sorted(paths.outbox.glob('*__sel_*.json'),
                   key=lambda p: p.stat().st_mtime)
    if not files:
        print('the human has not selected anything yet', file=sys.stderr)
        return 2
    d = json.loads(files[-1].read_text(encoding='utf-8'))
    print(json.dumps({
        'file': str(files[-1]), 'piece': d.get('piece'),
        'selection': d.get('selection'),
        'note_count': len(d.get('notes') or []),
        'requested_change': d.get('requested_change'),
        'tracks': sorted({n['track'] for n in (d.get('notes') or [])}),
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_edits(args):
    from . import room
    paths, _ = _pieces(args)
    client, _ = room.ensure_server(paths)
    res = client.get('/api/pending_edits')
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_pieces(args):
    paths, pieces = _pieces(args)
    print(f'root: {paths.root}')
    for p in pieces:
        print(f'  {p.id:<48s} {"audio" if p.audio else "  -  "}  {p.group}')
    print(f'{len(pieces)} piece(s)')
    return 0


# ────────────────────────── editing ──────────────────────────
def cmd_info(args):
    eng = _engine(args)
    piece = eng.find(args.piece)
    print(json.dumps(eng.summary(piece), ensure_ascii=False, indent=2))
    return 0


def cmd_notes(args):
    eng = _engine(args)
    notes = eng.select(args.piece, **_filters(args))
    print(json.dumps(notes, ensure_ascii=False, indent=1 if args.pretty else None))
    print(f'# {len(notes)} note(s)', file=sys.stderr)
    return 0


def cmd_ops(args):
    from . import transform
    for name, help_text in sorted(transform.OPS.items()):
        print(f'{name:<18s} {help_text}')
    return 0


def cmd_instruments(args):
    from . import instruments
    q = (args.search or '').lower()
    for i, name in enumerate(instruments.GM_PROGRAMS):
        if q and q not in name.lower() and q not in instruments.program_category(i).lower():
            continue
        print(f'{i:3d}  {instruments.program_category(i):<22s} {name}')
    if args.drums:
        print('\nGM drum keys (channel 9):')
        for k in sorted(instruments.DRUM_NAMES):
            print(f'{k:3d}  {instruments.DRUM_NAMES[k]}')
    return 0


def cmd_apply(args):
    eng = _engine(args)
    piece = eng.find(args.piece)
    params = _params(args.param)
    filters = _filters(args)
    before = eng.select(piece, **filters)
    if args.dry_run:
        patch = ops.diff(before, ops.apply(before, args.op, **params))
        print(json.dumps({'piece': piece.id, 'op': args.op,
                          'selected': len(before), 'patch': patch},
                         ensure_ascii=False, indent=2))
        return 0
    res = eng.transform(piece, args.op, params, filters,
                        out=args.out, out_dir=args.out_dir)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get('ok') else 1


def cmd_add(args):
    eng = _engine(args)
    piece = eng.find(args.piece)
    res = eng.add_notes(piece, [{'track': args.track, 'start_tick': args.tick,
                                 'duration_ticks': args.dur, 'pitch': args.pitch,
                                 'velocity': args.vel, 'channel': args.channel}],
                        out=args.out, out_dir=args.out_dir)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_delete(args):
    eng = _engine(args)
    ids = [x.strip() for x in str(args.ids).split(',') if x.strip()]
    res = eng.delete_notes(eng.find(args.piece), ids, out=args.out,
                           out_dir=args.out_dir)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_samples(args):
    eng = _engine(args)
    try:
        return _samples_action(eng, args)
    except (ValueError, FileNotFoundError, KeyError) as exc:
        raise SystemExit(str(exc))   # one line, no traceback


def _samples_action(eng, args):
    piece = eng.find(args.piece)
    if args.action == 'list':
        print(json.dumps({'piece': piece.id, 'bindings': eng.sample_bindings(piece)},
                         ensure_ascii=False, indent=2))
        return 0
    if args.action == 'track-list':
        print(json.dumps({'piece': piece.id, 'bindings': eng.track_bindings(piece)},
                         ensure_ascii=False, indent=2))
        return 0
    if args.action in ('bind-track', 'unbind-track'):
        if not isinstance(args.track, int):
            raise SystemExit('--track is required for bind-track/unbind-track')
        if args.action == 'unbind-track':
            res = eng.unbind_track_sample(piece, args.track)
        else:
            if not args.source:
                raise SystemExit('--source is required for bind-track')
            res = eng.bind_track_sample(piece, args.track, args.source,
                                        gain=args.gain,
                                        root_pitch=args.root_pitch,
                                        loop=args.loop)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if not args.note:
        raise SystemExit('--note is required for bind/unbind')
    if args.action == 'bind':
        if not args.source:
            raise SystemExit('--source is required for bind')
        res = eng.bind_sample(piece, args.note, args.source,
                              gain=args.gain,
                              pitch_shift_semitones=args.shift,
                              offset_sec=args.offset, loop=args.loop)
    else:
        res = eng.unbind_sample(piece, args.note)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0

def cmd_set_track(args):
    eng = _engine(args)
    res = eng.set_track(eng.find(args.piece), args.index, out=args.out,
                        out_dir=args.out_dir, name=args.name,
                        program=args.program, channel=args.channel,
                        volume=args.volume, pan=args.pan)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def _points(spec: str) -> list[list[int]]:
    """'0:0,480:100' -> [[0, 0], [480, 100]]."""
    out = []
    for part in str(spec or '').split(','):
        part = part.strip()
        if not part:
            continue
        bits = part.replace('=', ':').split(':')
        if len(bits) != 2:
            raise SystemExit(f'--points wants tick:value pairs, got {part!r}')
        out.append([int(bits[0]), int(bits[1])])
    return out


def cmd_cc(args):
    eng = _engine(args)
    piece = eng.find(args.piece)
    res = eng.set_cc(piece, args.track, args.controller, _points(args.points),
                     out=args.out, out_dir=args.out_dir)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_meta(args):
    eng = _engine(args)
    meta = {}
    if args.tempo:
        meta['tempo'] = [{'tick': int(t), 'bpm': float(b)}
                         for t, b in (p.replace('=', ':').split(':') for p in args.tempo)]
    if args.sig:
        sigs = []
        for part in args.sig:
            tick, _, frac = part.partition(':')
            num, _, den = frac.partition('/')
            sigs.append({'tick': int(tick), 'numerator': int(num),
                         'denominator': int(den or 4)})
        meta['time_signatures'] = sigs
    if args.marker:
        meta['markers'] = []
        for part in args.marker:
            tick, _, text = part.partition(':')
            meta['markers'].append({'tick': int(tick), 'text': text})
    if not meta:
        raise SystemExit('give at least one of --tempo / --sig / --marker')
    res = eng.edit_meta(eng.find(args.piece), meta, out=args.out, out_dir=args.out_dir)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_history(args):
    eng = _engine(args)
    print(json.dumps(eng.history(args.piece), ensure_ascii=False, indent=2))
    return 0


def cmd_stems(args):
    eng = _engine(args)
    res = eng.stems(eng.find(args.piece))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get('ok') else 1


def cmd_offset(args):
    eng = _engine(args)
    print(json.dumps(eng.offset(eng.find(args.piece), force=args.force),
                     ensure_ascii=False, indent=2))
    return 0


def cmd_mcp(args):
    from . import mcp_server
    mcp_server._ENGINE = _engine(args)
    return mcp_server.main(review_only=args.review_only)


def cmd_check(args):
    paths, pieces = _pieces(args)
    print(f'aimusic-studio {__version__}')
    print(f'  python      : {sys.version.split()[0]}')
    if importlib.util.find_spec('mido') is not None:
        print('  mido        : installed')
    else:
        print('  mido        : MISSING  ->  pip install mido')
    try:
        from . import align
        a = align.available()
        print(f'  numpy       : {"yes" if a.get("numpy") else "no (offset falls back)"}')
    except Exception as e:                       # noqa: BLE001
        print(f'  numpy       : unavailable ({e})')
    print(f'  root        : {paths.root}  ({"exists" if paths.root.exists() else "MISSING"})')
    print(f'  data        : {paths.data}')
    print(f'  pieces      : {len(pieces)}')
    print(f'  soundfont   : {paths.soundfont or "not found (preview disabled)"}')
    print(f'  fluidsynth  : {paths.fluidsynth or "not found (preview disabled)"}')
    ok = bool(pieces) and paths.root.exists()
    print('verdict     :', 'ready' if ok else 'not ready — point --root at a folder with .mid files')
    return 0 if ok else 1


def main(argv=None):
    # Shared so that --root works both before and after the subcommand.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument('--root', default=argparse.SUPPRESS,
                        help='music library root (default: ./music, $AIMUSIC_ROOT, cwd)')
    common.add_argument('--midi', default=argparse.SUPPRESS,
                        help='work on a single .mid file')
    common.add_argument('--soundfont', default=argparse.SUPPRESS,
                        help='path to a .sf2 (default: $AIMUSIC_SOUNDFONT)')
    common.add_argument('--fluidsynth', default=argparse.SUPPRESS,
                        help='path to the fluidsynth binary')

    ap = argparse.ArgumentParser(prog='aimusic-studio', description=__doc__,
                                 parents=[common],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--version', action='version', version=__version__)

    sub = ap.add_subparsers(dest='cmd')

    def _sub(name, **kw):
        return sub.add_parser(name, parents=[common], **kw)

    def _sel_opts(p):
        p.add_argument('--track', help='track indexes, comma separated')
        p.add_argument('--program', help='GM program numbers, comma separated')
        p.add_argument('--category', help='GM categories, comma separated')
        p.add_argument('--name-contains', dest='name_contains')
        p.add_argument('--pitch-lo', dest='pitch_lo', type=int)
        p.add_argument('--pitch-hi', dest='pitch_hi', type=int)
        p.add_argument('--tick-lo', dest='tick_lo', type=int)
        p.add_argument('--tick-hi', dest='tick_hi', type=int)
        p.add_argument('--vel-lo', dest='vel_lo', type=int)
        p.add_argument('--vel-hi', dest='vel_hi', type=int)
        return p

    p = _sub('open', help='open the window in a browser (default)')
    p.add_argument('--say', help='say something in the chat pane first')
    p.add_argument('--no-browser', action='store_true')
    p.set_defaults(f=cmd_open)

    p = _sub('serve', help='run the server without opening a browser')
    p.add_argument('--host', default='127.0.0.1')
    p.add_argument('--port', type=int, default=8770)
    p.set_defaults(f=cmd_serve)

    p = _sub('say', help='agent -> window')
    p.add_argument('text')
    p.add_argument('--from', dest='sender', default='ai')
    p.add_argument('--kind', default='text')
    p.set_defaults(f=cmd_say)

    p = _sub('listen', help='window -> agent (blocks)')
    p.add_argument('--wait', type=float, default=30)
    p.set_defaults(f=cmd_listen)

    p = _sub('show', help='ask the window to show a piece')
    p.add_argument('piece')
    p.set_defaults(f=cmd_show)

    p = _sub('sel', help="read the human's latest selection")
    p.set_defaults(f=cmd_sel)

    p = _sub('edits', help='read what the human changed in the window')
    p.set_defaults(f=cmd_edits)

    p = _sub('pieces', help='list discovered pieces')
    p.set_defaults(f=cmd_pieces)

    p = _sub('info', help='tracks, instruments and note counts of one piece')
    p.add_argument('piece')
    p.set_defaults(f=cmd_info)

    p = _sel_opts(_sub('notes', help='list notes as JSON'))
    p.add_argument('piece')
    p.add_argument('--pretty', action='store_true')
    p.set_defaults(f=cmd_notes)

    p = _sub('ops', help='list available transforms')
    p.set_defaults(f=cmd_ops)

    p = _sub('instruments', help='list GM instruments / drum keys')
    p.add_argument('--search')
    p.add_argument('--drums', action='store_true')
    p.set_defaults(f=cmd_instruments)

    p = _sel_opts(_sub('apply', help='run a transform and write a new MIDI'))
    p.add_argument('piece')
    p.add_argument('--op', required=True)
    p.add_argument('--param', action='append', help='k=v, repeatable')
    p.add_argument('--out')
    p.add_argument('--out-dir')
    p.add_argument('--dry-run', action='store_true')
    p.set_defaults(f=cmd_apply)

    p = _sub('add', help='add one note and write a new MIDI')
    p.add_argument('piece')
    p.add_argument('--track', type=int, default=0)
    p.add_argument('--tick', type=int, default=0)
    p.add_argument('--dur', type=int, default=480)
    p.add_argument('--pitch', type=int, default=60)
    p.add_argument('--vel', type=int, default=100)
    p.add_argument('--channel', type=int, default=0)
    p.add_argument('--out')
    p.add_argument('--out-dir')
    p.set_defaults(f=cmd_add)

    p = _sub('delete', help='delete notes by id and write a new MIDI')
    p.add_argument('piece')
    p.add_argument('--ids', required=True, help='comma separated note ids')
    p.add_argument('--out')
    p.add_argument('--out-dir')
    p.set_defaults(f=cmd_delete)

    p = _sub('set-track', help='rename a track / change its instrument or mixer')
    p.add_argument('piece')
    p.add_argument('--index', type=int, required=True)
    p.add_argument('--name')
    p.add_argument('--program', type=int)
    p.add_argument('--channel', type=int)
    p.add_argument('--volume', type=int)
    p.add_argument('--pan', type=int)
    p.add_argument('--out')
    p.add_argument('--out-dir')
    p.set_defaults(f=cmd_set_track)

    p = _sub('samples', help='list / bind / remove note-keyed samples')
    p.add_argument('action', choices=['list', 'bind', 'unbind',
                                      'track-list', 'bind-track', 'unbind-track'])
    p.add_argument('piece')
    p.add_argument('--note', help='note id for bind/unbind')
    p.add_argument('--track', type=int, help='track index for track-* actions')
    p.add_argument('--source', help='path relative to the music root (bind only)')
    p.add_argument('--gain', type=float, default=1.0)
    p.add_argument('--shift', type=int, default=0,
                   help='pitch_shift_semitones')
    p.add_argument('--offset', type=float, default=0.0, help='offset_sec')
    p.add_argument('--root-pitch', dest='root_pitch', type=int, default=60,
                   help='track sample root pitch (default 60)')
    p.add_argument('--loop', action='store_true')
    p.set_defaults(f=cmd_samples)
    p = _sub('cc', help='replace one CC / pitch-bend lane and write a new MIDI')
    p.add_argument('piece')
    p.add_argument('--track', type=int, required=True)
    p.add_argument('--controller', required=True,
                   help='0-127, or PB for pitch bend')
    p.add_argument('--points', required=True,
                   help='tick:value pairs, e.g. 0:0,480:64')
    p.add_argument('--out')
    p.add_argument('--out-dir')
    p.set_defaults(f=cmd_cc)

    p = _sub('meta', help='replace tempo / time signatures / markers')
    p.add_argument('piece')
    p.add_argument('--tempo', action='append',
                   help='tick:bpm, repeatable (replaces the whole tempo map)')
    p.add_argument('--sig', action='append',
                   help='tick:num/den, repeatable')
    p.add_argument('--marker', action='append', help='tick:text, repeatable')
    p.add_argument('--out')
    p.add_argument('--out-dir')
    p.set_defaults(f=cmd_meta)

    p = _sub('history', help='saved-version history of one piece')
    p.add_argument('piece')
    p.set_defaults(f=cmd_history)

    p = _sub('stems', help='render one WAV per track + a mixdown')
    p.add_argument('piece')
    p.set_defaults(f=cmd_stems)

    p = _sub('offset', help='estimate the audio <-> MIDI time offset')
    p.add_argument('piece')
    p.add_argument('--force', action='store_true')
    p.set_defaults(f=cmd_offset)

    p = _sub('mcp', help='run as an MCP stdio server')
    p.add_argument('--review-only', action='store_true',
                   help='offer reading, chat and proposals without direct save or export tools')
    p.set_defaults(f=cmd_mcp)

    p = _sub('check', help='diagnose the environment')
    p.set_defaults(f=cmd_check)

    args = ap.parse_args(argv)
    if not getattr(args, 'f', None):
        args.f = cmd_open
        args.say = None
        args.no_browser = False
    return args.f(args)


if __name__ == '__main__':
    sys.exit(main())
