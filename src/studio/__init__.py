"""aimusic-studio — a MIDI workspace shared by an AI agent and a human.

Layers
------
config      : where the library lives (project root, soundfont, synth binary)
library     : discover pieces, pair MIDI with audio
midi        : MIDI -> JSON for the browser (tempo map, bars, track metadata)
instruments : General MIDI program / drum tables (one source of truth)
edit        : one all-or-nothing patch writer (add/delete/update, never overwrite)
transform   : pure note transforms (transpose, quantize, humanize, ...)
ops         : the operation layer shared by HTTP, CLI and MCP
engine      : CLI/MCP engine on top of ops + edit
align       : audio <-> MIDI time-offset estimation (optional numpy)
render      : optional fast preview (FluidSynth), degrades gracefully
room        : the two-way mailbox between the window and the agent
server      : local HTTP server (static UI + JSON API + audio)
mcp_server  : the same tools exposed over MCP stdio
cli         : `aimusic-studio` entry point
"""
__version__ = '0.5.0'
