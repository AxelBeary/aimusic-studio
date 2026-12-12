"""General MIDI tables — the single source of truth for program and drum names.

Why a module and not a dict sprinkled around: the browser needs a picker, the
MIDI reader needs a display name, the CLI needs a searchable list and the agent
face needs categories to filter "just the strings". One table, four callers.

Values are General MIDI Level 1 (programs are 0-based, as in the MIDI spec).
"""
from __future__ import annotations

__all__ = [
    'DRUM_NAMES',
    'GM_CATEGORIES',
    'GM_PROGRAMS',
    'channel_hint',
    'drum_name',
    'instrument_label',
    'is_drum_channel',
    'program_category',
    'program_name',
]

# 16 families of 8 programs, in spec order.
GM_CATEGORIES = [
    'Piano', 'Chromatic Percussion', 'Organ', 'Guitar',
    'Bass', 'Strings', 'Ensemble', 'Brass',
    'Reed', 'Pipe', 'Synth Lead', 'Synth Pad',
    'Synth Effects', 'Ethnic', 'Percussive', 'Sound Effects',
]

GM_PROGRAMS = [
    # 0-7 Piano
    'Acoustic Grand Piano', 'Bright Acoustic Piano', 'Electric Grand Piano',
    'Honky-tonk Piano', 'Electric Piano 1', 'Electric Piano 2', 'Harpsichord',
    'Clavinet',
    # 8-15 Chromatic Percussion
    'Celesta', 'Glockenspiel', 'Music Box', 'Vibraphone', 'Marimba',
    'Xylophone', 'Tubular Bells', 'Dulcimer',
    # 16-23 Organ
    'Drawbar Organ', 'Percussive Organ', 'Rock Organ', 'Church Organ',
    'Reed Organ', 'Accordion', 'Harmonica', 'Tango Accordion',
    # 24-31 Guitar
    'Acoustic Guitar (nylon)', 'Acoustic Guitar (steel)',
    'Electric Guitar (jazz)', 'Electric Guitar (clean)',
    'Electric Guitar (muted)', 'Overdriven Guitar', 'Distortion Guitar',
    'Guitar Harmonics',
    # 32-39 Bass
    'Acoustic Bass', 'Electric Bass (finger)', 'Electric Bass (pick)',
    'Fretless Bass', 'Slap Bass 1', 'Slap Bass 2', 'Synth Bass 1', 'Synth Bass 2',
    # 40-47 Strings
    'Violin', 'Viola', 'Cello', 'Contrabass', 'Tremolo Strings',
    'Pizzicato Strings', 'Orchestral Harp', 'Timpani',
    # 48-55 Ensemble
    'String Ensemble 1', 'String Ensemble 2', 'Synth Strings 1',
    'Synth Strings 2', 'Choir Aahs', 'Voice Oohs', 'Synth Voice',
    'Orchestra Hit',
    # 56-63 Brass
    'Trumpet', 'Trombone', 'Tuba', 'Muted Trumpet', 'French Horn',
    'Brass Section', 'Synth Brass 1', 'Synth Brass 2',
    # 64-71 Reed
    'Soprano Sax', 'Alto Sax', 'Tenor Sax', 'Baritone Sax', 'Oboe',
    'English Horn', 'Bassoon', 'Clarinet',
    # 72-79 Pipe
    'Piccolo', 'Flute', 'Recorder', 'Pan Flute', 'Blown Bottle',
    'Shakuhachi', 'Whistle', 'Ocarina',
    # 80-87 Synth Lead
    'Lead 1 (square)', 'Lead 2 (sawtooth)', 'Lead 3 (calliope)',
    'Lead 4 (chiff)', 'Lead 5 (charang)', 'Lead 6 (voice)', 'Lead 7 (fifths)',
    'Lead 8 (bass + lead)',
    # 88-95 Synth Pad
    'Pad 1 (new age)', 'Pad 2 (warm)', 'Pad 3 (polysynth)', 'Pad 4 (choir)',
    'Pad 5 (bowed)', 'Pad 6 (metallic)', 'Pad 7 (halo)', 'Pad 8 (sweep)',
    # 96-103 Synth Effects
    'FX 1 (rain)', 'FX 2 (soundtrack)', 'FX 3 (crystal)', 'FX 4 (atmosphere)',
    'FX 5 (brightness)', 'FX 6 (goblins)', 'FX 7 (echoes)', 'FX 8 (sci-fi)',
    # 104-111 Ethnic
    'Sitar', 'Banjo', 'Shamisen', 'Koto', 'Kalimba', 'Bag pipe', 'Fiddle',
    'Shanai',
    # 112-119 Percussive
    'Tinkle Bell', 'Agogo', 'Steel Drums', 'Woodblock', 'Taiko Drum',
    'Melodic Tom', 'Synth Drum', 'Reverse Cymbal',
    # 120-127 Sound Effects
    'Guitar Fret Noise', 'Breath Noise', 'Seashore', 'Bird Tweet',
    'Telephone Ring', 'Helicopter', 'Applause', 'Gunshot',
]

# General MIDI percussion key map (channel 10 in 1-based = index 9 here).
DRUM_NAMES = {
    35: 'Acoustic Bass Drum', 36: 'Bass Drum 1', 37: 'Side Stick',
    38: 'Acoustic Snare', 39: 'Hand Clap', 40: 'Electric Snare',
    41: 'Low Floor Tom', 42: 'Closed Hi-Hat', 43: 'High Floor Tom',
    44: 'Pedal Hi-Hat', 45: 'Low Tom', 46: 'Open Hi-Hat', 47: 'Low-Mid Tom',
    48: 'Hi-Mid Tom', 49: 'Crash Cymbal 1', 50: 'High Tom', 51: 'Ride Cymbal 1',
    52: 'Chinese Cymbal', 53: 'Ride Bell', 54: 'Tambourine', 55: 'Splash Cymbal',
    56: 'Cowbell', 57: 'Crash Cymbal 2', 58: 'Vibraslap', 59: 'Ride Cymbal 2',
    60: 'Hi Bongo', 61: 'Low Bongo', 62: 'Mute Hi Conga', 63: 'Open Hi Conga',
    64: 'Low Conga', 65: 'High Timbale', 66: 'Low Timbale', 67: 'High Agogo',
    68: 'Low Agogo', 69: 'Cabasa', 70: 'Maracas', 71: 'Short Whistle',
    72: 'Long Whistle', 73: 'Short Guiro', 74: 'Long Guiro', 75: 'Claves',
    76: 'Hi Wood Block', 77: 'Low Wood Block', 78: 'Mute Cuica',
    79: 'Open Cuica', 80: 'Mute Triangle', 81: 'Open Triangle',
}

DRUM_CHANNEL = 9


def _clamp_program(p: int) -> int:
    return max(0, min(127, int(p)))


def program_name(program: int) -> str:
    """GM name for a 0-based program. Out-of-range values are clamped, not raised."""
    return GM_PROGRAMS[_clamp_program(program)]


def program_category(program: int) -> str:
    """One of GM_CATEGORIES (8 programs per family)."""
    return GM_CATEGORIES[_clamp_program(program) // 8]


def is_drum_channel(channel: int) -> bool:
    """True for MIDI channel 9 (0-based), which is the GM percussion channel."""
    return int(channel) == DRUM_CHANNEL


def drum_name(note: int) -> str:
    """GM percussion name, or a stable fallback for keys outside 35-81."""
    return DRUM_NAMES.get(int(note), f'Drum {int(note)}')


def channel_hint(program: int) -> int:
    """A safe channel for a new track: 0..15, never 9 (that one is percussion).

    Deterministic for a given program so repeated imports stay on one channel.
    """
    p = _clamp_program(program)
    ch = p % 16
    if ch == DRUM_CHANNEL:
        ch = 0
    return ch


def instrument_label(program: int, channel: int | None = None) -> str:
    """Display label: 'Drums' for the percussion channel, the GM name otherwise."""
    if channel is not None and is_drum_channel(channel):
        return 'Drums'
    return program_name(program)
