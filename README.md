# AI-Video-Editor

An AI agent that edits video by operating the real **CapCut Desktop** on Windows through screenshots, mouse and keyboard, with MCP servers for stock-media search, an evidence-gated workflow ledger and export verification. FFmpeg is used only to inspect and validate files, never to do the editing.

- Setup, Claude Code connection, diagnostics and the manual acceptance test: [docs/SETUP_WINDOWS.md](docs/SETUP_WINDOWS.md)
- Agent rules: [AGENTS.md](AGENTS.md)
- Operating manual for the agent: [skills/capcut-editor/SKILL.md](skills/capcut-editor/SKILL.md)

**Status:** servers, workflow and tests are verified on Linux (`python -m pytest tests -q`). Desktop control against a real Windows/CapCut install is **not yet verified**; follow the acceptance test in the setup guide.
