# Studio co-writing: current proposal flow

This document describes the code currently in Studio, not a promise that the Studio proposal queue is already backed by Conductor.

## Start a review session

Use `aimusic-studio mcp --review-only --root ./music-project` as your MCP host's
stdio command. Use the same folder as the local Studio window. This session can
read notes, analyze, chat and propose. A direct save, sample binding, annotation
change or export is refused even if the host remembers an old tool name.
Other local programs and the browser keep their own capabilities.

Ask the agent to soften the opening note. Have it check `read_pending_edits`
first. If the phrase has unsaved changes, save them and reopen the new version
before proposing. Use the exact piece and base returned by `read_notes` and
replace NOTE_ID with a returned id. For a note currently louder than 64, use
`{"updates":[{"id":"NOTE_ID","velocity":64}]}` as the patch. In **待审核**, compare
before and after. After approval, read the accepted `piece_id` and check the
velocity. Stop on rejection. After a conflict, read the source again.

## Current flow

1. An agent reads a piece and its proposal revision, then calls the MCP tool `propose_patch` with a note patch and/or `track_edits` and a short summary.
2. Studio checks that the current MIDI still matches the supplied SHA-256 base, applies the patch to a copy, validates the MIDI, rejects new same-channel/same-pitch overlaps, and builds a short before/after note preview plus track/CC/meta summaries.
3. The browser proposal dialog lets the user audition and accept or reject the candidate.
4. Accept creates a **new MIDI version** under Studio's edits area; it does not overwrite the source. Source hash is checked again before publication. Reject does not publish the candidate.
5. MCP can read proposal status. Reopening the same library restores pending candidates, recent decisions and markers from the reviews folder in Studio's data directory. One Studio process owns writes. Completed entries discard candidate bytes. Chat and unsaved edits remain temporary.

Use **标记此处** to flag the two seconds on either side of the playhead. Open **待审核 → 试听 / 查看** to compare matching 2–30 second excerpts. FluidSynth renders the source and candidate with the same SoundFont. Switching A/B keeps the same clock and preserves level changes. The comparison omits Studio mix settings, custom samples and paired audio. With no sound engine, use the simple note preview. For unchanged notes, **听旋律** plays one shared sketch that cannot reproduce changes in instruments or controllers.

The proposal subset supports note updates, additions and deletions, plus `track_edits` with `name/program/channel/volume/pan`, `cc_edits` (controller lanes / pitch bend) and `meta_edits` (`tempo` / `time_signatures` / `markers` / `key_signatures`). A proposal may change tracks, CC or meta only; its note preview is then empty and the dialog lists the **track changes**, **cc_changes** and **meta_changes** from the preview payload. No-op edits and out-of-range values are rejected before anything is staged. Malformed meta entries (non-objects, missing or non-positive `bpm`, non-positive numerator/denominator, `fifths` outside -7..7), invalid CC controllers and bad point arrays all return 400 instead of falling back to defaults. Full-score round-tripping through Conductor is intentionally not part of this flow; Studio MIDI remains the content source of truth.

## Limits that must remain visible

- This is a cooperative local workflow, **not a hostile-agent security boundary**. The decision route checks same-origin request headers, but it does not authenticate a human identity. A process with the same local account can call local services or forge headers.
- Without `--review-only`, MCP exposes other save-as operations for users who explicitly request an immediate saved copy. Those operations are not equivalent to the reviewable proposal flow.
- Conductor's journaled score proposals are separate from this Studio MIDI proposal queue today. Do not report a Studio decision as durable in Conductor until the bridge is implemented and tested.
- Proposal queue limits, byte caps and preview limits are implementation safeguards, not authorization.

## Verification

Run the Studio tests from the workspace root:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python -B -m pytest -p no:cacheprovider src/studio/tests -q
```

The test result is tied to the tested workspace version; it does not establish that a human approval cannot be bypassed by same-account code.

## Saving and identity

The proposal overlap guard checks peak simultaneous notes per channel and pitch
across tracks. Moving an existing overlap without increasing the peak is allowed.
Direct save-as uses a separate path without the proposal overlap guard.

On a direct patch, use `deleted_ids` before `id_map` to follow note identities.
Studio remaps sample bindings on save. Check `orphan_bindings` for any that
could not be placed. See [sampling](SAMPLING.md).

When specifying `duration_ticks` in a proposal, use at least one tick. To change
only the velocity of a zero-length note, omit its duration. The direct patch
editor also supports explicitly setting duration to zero. Moving a zero-length
note normalizes its length to one tick.
