"""Acceptance tests for studio.notation (staff layout, no I/O, no mido).

Written against standard five-line staff rules:
  * bottom line of a clef = step 0, every line/space up = +1;
  * treble bottom E4, bass G2, alto F3; middle line = step 4;
  * ledger lines sit on even steps, one is needed already at C4 (-2, treble)
    and A5 (10, treble) because the note itself is outside the five lines;
  * a natural letter never acquires an accidental just because the caller
    prefers flats; B natural stays B (accidental 0), not Cb;
  * beams join adjacent notes (no gap / rest) inside one measure, are grouped
    per beat, and never cross a bar line;
  * stem direction follows the note farthest from the middle line.
"""
import sys
from copy import deepcopy
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from studio import notation  # noqa: E402


def note(pitch, start=0, dur=480):
    return {'pitch': pitch, 'start_tick': start, 'duration_ticks': dur,
            'velocity': 90, 'track': 0, 'channel': 0}


# ────────────────────────────── spell ──────────────────────────────

def test_spell_naturals_and_octave_steps():
    c4 = notation.spell(60)
    assert (c4['step'], c4['octave'], c4['letter'], c4['accidental'],
            c4['name']) == (28, 4, 'C', 0, 'C4')
    assert notation.spell(23)['step'] == 6 and notation.spell(23)['name'] == 'B0'
    assert notation.spell(24)['step'] == 7 and notation.spell(24)['name'] == 'C1'
    assert notation.spell(0)['step'] == -7 and notation.spell(0)['name'] == 'C-1'


def test_spell_black_keys_sharp_and_flat():
    assert notation.spell(61, 'sharp')['name'] == 'C#4'
    assert notation.spell(61, 'sharp')['step'] == 28
    assert notation.spell(61, 'flat')['name'] == 'Db4'
    assert notation.spell(61, 'flat')['step'] == 29
    assert notation.spell(70, 'sharp')['name'] == 'A#4'
    assert notation.spell(70, 'flat')['name'] == 'Bb4'
    assert notation.spell(66, 'sharp')['name'] == 'F#4'
    assert notation.spell(66, 'flat')['name'] == 'Gb4'


def test_spell_flat_keeps_natural_letters():
    # standard: pitch class 11 is B natural; "prefer flat" only flats black keys
    b4 = notation.spell(71, 'flat')
    assert (b4['letter'], b4['accidental'], b4['octave'], b4['step'],
            b4['name']) == ('B', 0, 4, 34, 'B4')


def test_spell_forced_letter_gives_b_sharp():
    # B#3 sounds like C4 but is drawn one step lower (task requires B#)
    b_sharp = notation.spell(60, 'B')
    assert b_sharp['name'] == 'B#3'
    assert (b_sharp['letter'], b_sharp['accidental'], b_sharp['octave'],
            b_sharp['step']) == ('B', 1, 3, 27)


def test_spell_unknown_prefer_is_rejected():
    with pytest.raises(ValueError):
        notation.spell(60, 'sharpish')


def test_spell_clamps_pitch():
    assert notation.spell(-40)['name'] == 'C-1'
    assert notation.spell(300)['name'] == 'G9'


# ─────────────────────────── staff_step ───────────────────────────

def test_staff_step_treble():
    assert notation.staff_step(64, 'treble') == 0     # E4 bottom line
    assert notation.staff_step(65, 'treble') == 1     # F4 space
    assert notation.staff_step(71, 'treble') == 4     # B4 middle line
    assert notation.staff_step(77, 'treble') == 8     # F5 top line
    assert notation.staff_step(60, 'treble') == -2    # C4 first ledger below


def test_staff_step_bass():
    assert notation.staff_step(43, 'bass') == 0       # G2
    assert notation.staff_step(45, 'bass') == 1       # A2
    assert notation.staff_step(47, 'bass') == 2       # B2
    assert notation.staff_step(53, 'bass') == 6       # F3
    assert notation.staff_step(57, 'bass') == 8       # A3 top line


def test_staff_step_alto():
    assert notation.staff_step(53, 'alto') == 0       # F3
    assert notation.staff_step(55, 'alto') == 1       # G3
    assert notation.staff_step(60, 'alto') == 4       # C4 middle line
    assert notation.staff_step(64, 'alto') == 6       # E4
    assert notation.staff_step(67, 'alto') == 8       # G4 top line


def test_staff_step_ignores_accidental_and_rejects_unknown_clef():
    assert notation.staff_step(61, 'treble') == notation.staff_step(60, 'treble')
    assert notation.staff_step(54, 'bass') == notation.staff_step(53, 'bass')
    with pytest.raises(ValueError):
        notation.staff_step(60, 'tenor')


# ────────────────────────── ledger_lines ──────────────────────────

def test_ledger_lines_inside_staff():
    for step in (-1, 0, 1, 4, 8, 9):
        assert notation.ledger_lines(step) == []


def test_ledger_lines_below_staff():
    assert notation.ledger_lines(-2) == [-2]           # C4
    assert notation.ledger_lines(-3) == [-2]
    assert notation.ledger_lines(-4) == [-4, -2]   # list order is unspecified
    assert notation.ledger_lines(-6) == [-6, -4, -2]


def test_ledger_lines_above_staff():
    assert notation.ledger_lines(10) == [10]           # A5
    assert notation.ledger_lines(11) == [10]
    assert notation.ledger_lines(12) == [10, 12]
    assert notation.ledger_lines(14) == [10, 12, 14]


# ────────────────────────── choose_clef ──────────────────────────

def test_choose_clef_threshold():
    assert notation.choose_clef([note(43), note(45), note(47), note(50)]) == 'bass'
    assert notation.choose_clef([note(72), note(74), note(76), note(77)]) == 'treble'
    assert notation.choose_clef([note(59)]) == 'bass'
    assert notation.choose_clef([note(60)]) == 'treble'
    assert notation.choose_clef([]) == 'treble'


# ───────────────────────────── layout ─────────────────────────────

def test_layout_empty_input():
    assert notation.layout([], 480) == {'clef': 'treble', 'notes': [],
                                        'measures': [], 'beams': []}
    assert notation.layout(None, 480)['notes'] == []


def test_layout_measure_split_4_4():
    result = notation.layout([note(60, 0, 1920), note(62, 1920, 1920)], 480)
    assert result['clef'] == 'treble'
    assert result['measures'] == [
        {'index': 0, 'start_tick': 0, 'end_tick': 1920, 'beats': 4.0},
        {'index': 1, 'start_tick': 1920, 'end_tick': 3840, 'beats': 4.0},
    ]
    assert [n['measure'] for n in result['notes']] == [0, 1]
    assert [n['beat'] for n in result['notes']] == [0.0, 0.0]


def test_layout_measures_report_beats():
    result = notation.layout([note(60, 0, 1920)], 480)
    assert [m['beats'] for m in result['measures']] == [4.0]


def test_layout_divisions_quarter_beat_units():
    sixteenth = note(72, 480, 120)
    d4 = notation.layout([sixteenth], 480, divisions=4)['notes'][0]
    assert d4['start_div'] == 4 and d4['dur_div'] == 1   # 16th = 1 unit
    assert d4['x_beats'] == 1.0 and d4['dur_beats'] == 0.25
    d8 = notation.layout([sixteenth], 480, divisions=8)['notes'][0]
    assert d8['start_div'] == 8 and d8['dur_div'] == 2
    assert notation.layout([sixteenth], 480)['notes'][0]['dur_div'] == 1


def test_layout_stems_follow_step():
    low = notation.layout([note(60)], 480)['notes'][0]
    mid = notation.layout([note(71)], 480)['notes'][0]
    high = notation.layout([note(79)], 480)['notes'][0]
    assert (low['step'], low['stem']) == (-2, 'up')
    assert (mid['step'], mid['stem']) == (4, 'down')
    assert (high['step'], high['stem']) == (9, 'down')


def test_layout_beams_contiguous_16ths():
    run = [note(60, 0, 120), note(62, 120, 120), note(64, 240, 120), note(65, 360, 120)]
    beams = notation.layout(run, 480)['beams']
    assert len(beams) == 1
    assert beams[0]['measure'] == 0
    assert beams[0]['beats'] == [0.0, 0.25, 0.5, 0.75]
    assert beams[0]['dir'] == 'up'
    quarters = [note(60, 0, 480), note(62, 480, 480)]
    assert notation.layout(quarters, 480)['beams'] == []


def test_layout_beams_do_not_span_gaps():
    # a 16th on beat 0 and another on 0.75: a rest sits between them
    gapped = [note(60, 0, 120), note(62, 360, 120)]
    assert notation.layout(gapped, 480)['beams'] == []


def test_layout_beams_do_not_cross_bars():
    notes = [note(60, 1680, 120), note(62, 1800, 120), note(64, 1920, 120)]
    beams = notation.layout(notes, 480)['beams']
    assert [b['measure'] for b in beams] == [0]
    assert beams[0]['beats'] == [3.5, 3.75]


def test_layout_beam_direction_follows_farthest_note():
    # chord steps 0 and 5: farthest from middle line (4) is step 0 -> stems up
    chord = [note(64, 0, 120), note(72, 0, 120), note(72, 0, 120),
             note(72, 0, 120), note(72, 0, 120)]
    beams = notation.layout(chord, 480)['beams']
    assert beams and beams[0]['dir'] == 'up'


def test_layout_custom_bars_are_tick_pairs():
    result = notation.layout([note(60, 0, 480), note(64, 2000, 480)], 480,
                             bars=[(0, 1440), (1440, 3360)])
    assert [(m['start_tick'], m['end_tick']) for m in result['measures']] == [
        (0, 1440), (1440, 3360)]
    second = result['notes'][1]
    assert second['measure'] == 1
    assert second['beat'] == pytest.approx((2000 - 1440) / 480, abs=1e-4)


def test_layout_clamps_pitch():
    clamped = notation.layout([note(-50, 0, 480), note(999, 480, 480)], 480)
    assert [n['pitch'] for n in clamped['notes']] == [0, 127]


def test_layout_bar_boundary_belongs_to_next_bar():
    result = notation.layout([note(60, 1920, 480)], 480)
    assert result['notes'][0]['measure'] == 1
    assert result['notes'][0]['beat'] == 0.0


def test_layout_does_not_mutate_input():
    notes = [note(60, 0, 480), note(64, 480, 960)]
    snapshot = deepcopy(notes)
    notation.layout(notes, 480)
    notation.choose_clef(notes)
    notation.spell(60)
    assert notes == snapshot
