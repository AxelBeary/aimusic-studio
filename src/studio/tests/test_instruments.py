"""Tests for the General MIDI Level 1 tables in studio.instruments."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from studio import instruments  # noqa: E402


def test_table_sizes_match_gm1():
    assert len(instruments.GM_PROGRAMS) == 128
    assert len(instruments.GM_CATEGORIES) == 16
    assert len(instruments.DRUM_NAMES) == 47


def test_programs_are_128_unique_labels():
    assert all(isinstance(name, str) and name for name in instruments.GM_PROGRAMS)
    assert len(set(instruments.GM_PROGRAMS)) == 128


def test_categories_in_standard_order():
    assert instruments.GM_CATEGORIES == [
        'Piano', 'Chromatic Percussion', 'Organ', 'Guitar',
        'Bass', 'Strings', 'Ensemble', 'Brass',
        'Reed', 'Pipe', 'Synth Lead', 'Synth Pad',
        'Synth Effects', 'Ethnic', 'Percussive', 'Sound Effects',
    ]


def test_known_program_names():
    expected = {
        0: 'Acoustic Grand Piano',
        7: 'Clavinet',
        15: 'Dulcimer',
        40: 'Violin',
        42: 'Cello',
        47: 'Timpani',
        56: 'Trumpet',
        60: 'French Horn',
        73: 'Flute',
        79: 'Ocarina',
        87: 'Lead 8 (bass + lead)',
        104: 'Sitar',
        112: 'Tinkle Bell',
        118: 'Synth Drum',
        127: 'Gunshot',
    }
    assert len(expected) >= 12
    for program, name in expected.items():
        assert instruments.program_name(program) == name


def test_program_name_covers_every_index():
    for program in range(128):
        assert instruments.program_name(program) == instruments.GM_PROGRAMS[program]


def test_category_of_each_program_block():
    assert instruments.program_category(0) == 'Piano'
    assert instruments.program_category(7) == 'Piano'
    assert instruments.program_category(8) == 'Chromatic Percussion'
    assert instruments.program_category(40) == 'Strings'
    assert instruments.program_category(56) == 'Brass'
    assert instruments.program_category(73) == 'Pipe'
    assert instruments.program_category(104) == 'Ethnic'
    assert instruments.program_category(112) == 'Percussive'
    assert instruments.program_category(120) == 'Sound Effects'
    for program in range(128):
        assert instruments.program_category(program) == instruments.GM_CATEGORIES[program // 8]


def test_out_of_range_programs_are_clamped():
    # program_name's docstring promises clamping, not ValueError.
    assert instruments.program_name(-1) == 'Acoustic Grand Piano'
    assert instruments.program_name(-999) == instruments.GM_PROGRAMS[0]
    assert instruments.program_name(128) == 'Gunshot'
    assert instruments.program_name(999) == instruments.GM_PROGRAMS[127]
    assert instruments.program_category(-1) == 'Piano'
    assert instruments.program_category(128) == 'Sound Effects'


def test_drum_map_covers_keys_35_to_81():
    assert set(instruments.DRUM_NAMES) == set(range(35, 82))
    expected = {
        35: 'Acoustic Bass Drum',
        36: 'Bass Drum 1',
        38: 'Acoustic Snare',
        42: 'Closed Hi-Hat',
        44: 'Pedal Hi-Hat',
        46: 'Open Hi-Hat',
        49: 'Crash Cymbal 1',
        51: 'Ride Cymbal 1',
        81: 'Open Triangle',
    }
    for note, name in expected.items():
        assert instruments.DRUM_NAMES[note] == name
        assert instruments.drum_name(note) == name


def test_drum_name_falls_back_for_non_gm_keys():
    assert instruments.drum_name(34) == 'Drum 34'
    assert instruments.drum_name(82) == 'Drum 82'
    assert instruments.drum_name(0) == 'Drum 0'


def test_only_channel_9_is_drum():
    assert instruments.is_drum_channel(9) is True
    assert [ch for ch in range(16) if instruments.is_drum_channel(ch)] == [9]
    assert instruments.is_drum_channel(-1) is False
    assert instruments.is_drum_channel(16) is False


def test_channel_hint_is_melodic_and_stable():
    for program in list(range(128)) + [-5, 200]:
        channel = instruments.channel_hint(program)
        assert 0 <= channel <= 15
        assert channel != 9
        assert channel == instruments.channel_hint(program)
    assert instruments.channel_hint(-1) == instruments.channel_hint(0)
    assert instruments.channel_hint(200) == instruments.channel_hint(127)


def test_instrument_label_switches_on_drum_channel():
    assert instruments.instrument_label(0) == 'Acoustic Grand Piano'
    assert instruments.instrument_label(0, None) == 'Acoustic Grand Piano'
    assert instruments.instrument_label(0, 0) == 'Acoustic Grand Piano'
    assert instruments.instrument_label(118, 0) == 'Synth Drum'
    assert instruments.instrument_label(118, 9) == 'Drums'
    assert instruments.instrument_label(0, 9) == 'Drums'
    assert instruments.instrument_label(200) == 'Gunshot'
