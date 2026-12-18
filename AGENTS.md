# AI-Video-Editor — Canonical Agent Instructions

Operate the real **CapCut Desktop** application like a human editor using live screenshots, mouse actions, and keyboard input. Never replace CapCut editing with FFmpeg rendering scripts or synthetic timeline files. FFmpeg/ffprobe may only inspect and validate files.

## Canonical Skill
Always follow `skills/capcut-editor/SKILL.md`. It separates CapCut facts documented by CapCut (`[DOC]`), tool facts (`[TOOL]`), and unverified assumptions (`[UNVERIFIED]`); respect those labels.

## MCP Servers (3)
1. `computer-use` — default `rwarx/opencode-computer-use` (Windows, 36 `computer_*` tools), pinned to a reviewed commit in `requirements-desktop.txt`. Screenshots, window focus, mouse/drag/scroll, keyboard, waits. It reports failures as plain text starting with `ERROR (`, not as MCP errors. The alternative `open-computer-use` was evaluated and does not meet the requirements (no wait / active-window / focus tools); see `docs/SETUP_WINDOWS.md`.
2. `media-tools` (`mcp_servers/media_tools_server.py`) — official-API stock video/music/SFX search, downloads resolved from the provider API by ID, deduplication, file validation.
3. `workflow-tools` (`mcp_servers/workflow_tools_server.py`) — project state (stages `1_understand_brief` … `9_export_verify`, then `10_completed`), evidence-gated operation ledger, `capture_screen`, screenshot diffing, export verification.

## Hard Rules
- Never invent search results, download URLs, or asset metadata, and never substitute generated footage/music for curated media.
- Never assume fixed UI coordinates; take a fresh screenshot before clicking or dragging.
- Never mark an edit operation `verified` without evidence: a written description AND at least one screenshot/file saved inside the project (use `capture_screen`) taken after the action. The server enforces this.
- Never mark a project `10_completed` until `verify_export` succeeds. It requires ffprobe, a stable file size, matching resolution, and (when ffmpeg is present) a full decode.
- A tool returning without error is not evidence that the UI changed. Look at a fresh screenshot.
- Do not claim CapCut automation works on a machine until `python -m adapters.diagnose` reports desktop control VERIFIED there AND the acceptance test in `docs/SETUP_WINDOWS.md` has been performed.
- Never enter credentials, accept purchases/licences, or use Pro-badged items without the user's explicit say-so.

## Setup and diagnostics
`docs/SETUP_WINDOWS.md`. Quick check: `python -m adapters.diagnose`. Tests: `python -m pytest tests -q`.
