# aimusic-core prototype snapshot

`aimusic-core-20261206.zip` (309 KB, 140 entries) is an optional, read-only
snapshot of the `aimusic-core` prototype: a Rust MIDI kernel, a pyo3 binding, a
WebSocket bridge, a React piano roll, an MCP server and a Windows re-test kit.
The Python app in `src/` does not depend on it.

- Source version: `da3295c` (3 local commits; the zip has no `.git` history)
- Related PR: https://github.com/AxelBeary/aimusic-studio/pull/1
- Included: `SNAPSHOT.md`, `crates/{core,bind,mcp,server}`, `apps/desktop`,
  `docs/` (PROTOCOL/WIRE/UPSTREAM-FINDINGS), `fixtures/cases`, `tools/win-verify`
- Excluded: `.git`, `target/`, `node_modules/`, build outputs and caches

Unzip and run the kernel tests (Rust toolchain only, no other setup):

    unzip aimusic-core-20261206.zip && cd aimusic-core
    cargo test --manifest-path crates/core/Cargo.toml

`SNAPSHOT.md` inside the archive has the full inventory and measured numbers.
