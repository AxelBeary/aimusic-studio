# -*- coding: utf-8 -*-
"""Declarative song tests: readable assertions over one MIDI document.

A project can carry a small script of musical expectations and an agent can
run it after every edit instead of guessing whether the music still holds.
The DSL is one assertion per line, and ``#`` starts a comment when it is at
the start of a line or follows whitespace (so ``C#`` in a key name survives):

    assert in_scale >= 0.9        # alias of pitch_in_scale_rate
    assert polyphony <= 3
    assert pitch_range <= 36
    assert no_overlap
    assert key is C major        # uses theory.detect_key

Every line is checked independently: a malformed line becomes an
``{ok: false}`` row and the rest of the script still runs. The metric
formulas live in metrics.py; this module only parses, dispatches and formats.

A row is ``{line, ok, detail, value}`` where ``line`` is the 1-based source
line, ``value`` is the measured number (or detected key label / overlap
count), and ``detail`` is the sentence a human reads.
"""
from __future__ import annotations

import operator
import re
from pathlib import Path

from . import metrics, ops, theory

__all__ = [
    'ALIASES',
    'MAX_SCRIPT_BYTES',
    'SongTestError',
    'load_script',
    'parse_line',
    'run',
    'summarize',
]

#: Scripts are tiny text files; refuse anything bigger than this (bytes).
MAX_SCRIPT_BYTES = 64 * 1024

#: Friendly names accepted by the DSL, mapped to a metrics.analyze() key.
ALIASES = {
    'in_scale': 'pitch_in_scale_rate',
    'scale': 'scale_consistency',
    'pitches': 'n_pitches_used',
    'pitch_classes': 'n_pitch_classes_used',
    'range': 'pitch_range',
    'empty_beat': 'empty_beat_rate',
    'empty_measure': 'empty_measure_rate',
    'poly': 'polyphony',
    'poly_rate': 'polyphony_rate',
    'entropy': 'pitch_entropy',
    'pc_entropy': 'pitch_class_entropy',
    'groove': 'groove_consistency',
}

_OPS = {'>=': operator.ge, '<=': operator.le, '==': operator.eq,
        '!=': operator.ne, '>': operator.gt, '<': operator.lt}

_ASSERT_RE = re.compile(r'^assert\b\s*(?P<expr>.*)$', re.IGNORECASE)
_COMPARE_RE = re.compile(
    r'^(?P<name>[A-Za-z_][A-Za-z0-9_]*)'
    r'\s*(?P<op>>=|<=|==|!=|>|<)\s*'
    r'(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)$')
_KEY_RE = re.compile(r'^key\s+is\s+(?P<key>.+)$', re.IGNORECASE)
_MODE_NAMES = {'major': 'major', 'maj': 'major',
               'minor': 'minor', 'min': 'minor', 'm': 'minor'}


class SongTestError(ValueError):
    """A script line or file cannot be used (bad syntax, size, encoding...)."""


# ────────────────────────── parsing ──────────────────────────
def _strip_comment(raw: str) -> str:
    """Drop a ``#`` comment; a ``#`` glued to a token (C#, F#) is kept."""
    for i, ch in enumerate(raw):
        if ch == '#' and (i == 0 or raw[i - 1].isspace()):
            return raw[:i].strip()
    return raw.strip()


def _metric_name(name: str) -> str:
    key = name.strip().lower().replace('-', '_')
    return ALIASES.get(key, key)


def _parse_key(text: str) -> tuple[int, str]:
    """'C major' / 'C# minor' / 'Am' -> (root pitch class, 'major'|'minor')."""
    parts = text.split()
    if not parts:
        raise SongTestError('key needs a root, e.g. C major')
    head, rest = parts[0], ' '.join(parts[1:])
    if not rest and len(head) > 1 and head.lower().endswith('m'):
        head, rest = head[:-1], 'minor'
    mode = _MODE_NAMES.get((rest or 'major').lower())
    if mode is None:
        raise SongTestError(f'unknown key mode {rest!r} (use major or minor)')
    try:
        root = theory.parse_note(head)
    except ValueError as error:
        raise SongTestError(str(error)) from None
    return root, mode


def parse_line(text: str) -> dict:
    """Parse one assertion (comments already stripped) into a check spec.

    Returns ``{'kind': 'metric', 'metric', 'op', 'expected'}``,
    ``{'kind': 'no_overlap'}`` or ``{'kind': 'key', 'root', 'mode'}``.
    Raises SongTestError for a line that cannot be parsed.
    """
    text = _strip_comment(text)
    if not text:
        raise SongTestError('empty assertion')
    match = _ASSERT_RE.match(text)
    if not match:
        raise SongTestError(f'only assert lines are supported, got {_clip(text)!r}')
    expr = match.group('expr').strip()
    if not expr:
        raise SongTestError('assert needs an expression')
    if expr.lower() == 'no_overlap':
        return {'kind': 'no_overlap'}
    match = _KEY_RE.match(expr)
    if match:
        root, mode = _parse_key(match.group('key'))
        return {'kind': 'key', 'root': root, 'mode': mode}
    match = _COMPARE_RE.match(expr)
    if not match:
        raise SongTestError(f'cannot parse assertion {expr!r}')
    return {'kind': 'metric', 'metric': _metric_name(match.group('name')),
            'op': match.group('op'), 'expected': float(match.group('value'))}


# ────────────────────────── checks ──────────────────────────
def _num(value) -> str:
    return f'{value:.6g}' if isinstance(value, float) else str(value)


def _clip(text: str, limit: int = 80) -> str:
    return text if len(text) <= limit else text[:limit - 1] + '…'


def _melodic_notes(doc: dict) -> list[dict]:
    """Notes outside drum tracks (the same filter metrics.analyze() uses)."""
    drums = {int(t['index']) for t in doc.get('tracks') or [] if t.get('is_drum')}
    return [n for n in ops.notes_from_doc(doc) if n['track'] not in drums]


def _overlaps(doc: dict) -> list[str]:
    """Same track/channel/pitch notes whose tick spans overlap."""
    rows: dict[tuple, list] = {}
    for note in ops.notes_from_doc(doc):
        start = int(note['start_tick'])
        end = start + max(1, int(note['duration_ticks']))
        rows.setdefault((note['track'], note['channel'], note['pitch']),
                        []).append((start, end, note['id']))
    bad = []
    for (track, _channel, pitch), items in sorted(rows.items()):
        items.sort()
        farthest = None
        for start, end, note_id in items:
            if farthest is not None and start < farthest[1]:
                bad.append(f'track {track} pitch {pitch}: '
                           f'{farthest[2]} ({farthest[0]}-{farthest[1]}) '
                           f'overlaps {note_id} ({start}-{end})')
            if farthest is None or end > farthest[1]:
                farthest = (start, end, note_id)
    return bad


def _check_key(doc: dict, root: int, mode: str) -> tuple[bool, str, object]:
    got = theory.detect_key(_melodic_notes(doc))
    if not got.get('ok'):
        return False, f'key is undefined ({got.get("detail", "no notes")})', None
    label = f"{got['root_name']} {got['scale']}"
    ok = got['root'] == root and got['scale'] == mode
    expected = f'{theory.pc_name(root)} {mode}'
    detail = f'key={label}'
    if not ok:
        detail += f', expected {expected}'
    detail += f' (confidence {got.get("confidence")})'
    return ok, detail, label


def _evaluate(doc: dict, report: dict, spec: dict) -> tuple[bool, str, object]:
    kind = spec['kind']
    if kind == 'no_overlap':
        bad = _overlaps(doc)
        detail = 'no overlapping notes' if not bad else '; '.join(bad[:3])
        if len(bad) > 3:
            detail += f'; … {len(bad) - 3} more'
        return not bad, detail, len(bad)
    if kind == 'key':
        return _check_key(doc, spec['root'], spec['mode'])
    name = spec['metric']
    if name not in report:
        raise SongTestError(f'unknown metric {name!r}')
    actual = report[name]
    if actual is None:
        return False, f'{name} is undefined (no notes?)', None
    expected = spec['expected']
    ok = _OPS[spec['op']](actual, expected)
    return ok, f'{name}={_num(actual)} {spec["op"]} {_num(expected)}', actual


# ────────────────────────── running ──────────────────────────
def run(doc: dict, script: str, *, measure_ticks: int | None = None,
        root: int | None = None, mode: str = 'major') -> list[dict]:
    """Check every assertion line; never raises for a bad line.

    Returns one row per non-comment line: ``{line, ok, detail, value}``.
    An empty or comment-only script returns ``[]`` (summarize() reports it as
    not ok).
    """
    report = metrics.analyze(doc, measure_ticks=measure_ticks, root=root,
                             mode=mode)
    rows = []
    for number, raw in enumerate(str(script or '').splitlines(), 1):
        text = _strip_comment(raw)
        if not text:
            continue
        try:
            ok, detail, value = _evaluate(doc, report, parse_line(text))
        except SongTestError as error:
            ok, detail, value = False, str(error), None
        except Exception as error:              # noqa: BLE001 - keep going
            ok, detail, value = False, f'error: {error}', None
        rows.append({'line': number, 'ok': ok, 'detail': detail, 'value': value})
    return rows


def summarize(results: list[dict]) -> dict:
    """Counts for a run; an empty script is not a pass."""
    total = len(results)
    passed = sum(1 for row in results if row['ok'])
    return {'total': total, 'passed': passed, 'failed': total - passed,
            'ok': total > 0 and passed == total}


# ────────────────────────── script files ──────────────────────────
def load_script(path) -> str:
    """Read a UTF-8 assertion script, enforcing the size and empty checks."""
    script = Path(path)
    try:
        size = script.stat().st_size
    except OSError as error:
        raise SongTestError(f'cannot read script {script}: '
                            f'{error.strerror or error}') from error
    if size > MAX_SCRIPT_BYTES:
        raise SongTestError(f'script {script.name} is too large: {size} bytes '
                            f'(max {MAX_SCRIPT_BYTES})')
    try:
        text = script.read_text(encoding='utf-8')
    except UnicodeDecodeError as error:
        raise SongTestError(f'script {script.name} is not valid UTF-8: '
                            f'{error}') from error
    except OSError as error:
        raise SongTestError(f'cannot read script {script}: '
                            f'{error.strerror or error}') from error
    if not any(_strip_comment(line) for line in text.splitlines()):
        raise SongTestError(f'script {script.name} is empty')
    return text
