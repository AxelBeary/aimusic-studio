# aimusic-studio 0.7.0 · release candidate

- Use `mcp --review-only` for co-writing. The agent can inspect a score and submit a proposal. Review and audition it in Studio before accepting a new MIDI copy. Existing MCP configurations keep the full tool set.
- Discover the note fields of `propose_patch` from the tool list. Chinese messages and musical symbols use UTF-8 over stdio.
- Read annotations, analyze musical metrics and check a score against musical assertions. Sample playback can follow individual notes or tracks.
- The editor keeps unsaved work during an in-flight save. Playback, focus and large scores have additional browser regression coverage.

Requires Python 3.10+ and mido. The review queue lives in the local server process. Finish decisions before closing it. Keep the server on loopback.
