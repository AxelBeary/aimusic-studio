# Studio co-writing: current proposal flow

This document describes the code currently in Studio, not a promise that the Studio proposal queue is already backed by Conductor.

## Current flow

1. An agent reads a piece and its proposal revision, then calls the MCP tool `propose_patch` with a note-only patch and a short summary.
2. Studio checks that the current MIDI still matches the supplied SHA-256 base, applies the patch to a copy, validates the MIDI, rejects new same-channel/same-pitch overlaps, and builds a short before/after note preview.
3. The browser proposal dialog lets the user audition and accept or reject the candidate.
4. Accept creates a **new MIDI version** under Studio's edits area; it does not overwrite the source. Source hash is checked again before publication. Reject does not publish the candidate.
5. MCP can read proposal status, but the proposal/decision data and candidate bytes currently live only in the Studio process. A restart loses pending proposals.

The current note-patch subset supports updates, additions and deletions. Full-score round-tripping through Conductor is intentionally not part of this flow; Studio MIDI remains the content source of truth.

## Limits that must remain visible

- This is a cooperative local workflow, **not a hostile-agent security boundary**. The decision route checks same-origin request headers, but it does not authenticate a human identity. A process with the same local account can call local services or forge headers.
- MCP exposes other save-as operations for users who explicitly request an immediate saved copy. Those operations are not equivalent to the reviewable proposal flow.
- Conductor's journaled score proposals are separate from this Studio MIDI proposal queue today. Do not report a Studio decision as durable in Conductor until the bridge is implemented and tested.
- Proposal queue limits, byte caps and preview limits are implementation safeguards, not authorization.

## Verification

Run the Studio tests from the workspace root:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python -B -m pytest -p no:cacheprovider src/studio/tests -q
```

The test result is tied to the tested workspace version; it does not establish that a human approval cannot be bypassed by same-account code.
