# AI-Video-Editor — Canonical Agent Instructions

Operate the real **CapCut Desktop** application like a human editor using live screenshots, mouse actions, and keyboard input. Never replace CapCut editing with FFmpeg rendering scripts or synthetic timeline files. FFmpeg/ffprobe may only inspect, analyse (frames, thumbnails, audio levels) and validate files.

## Canonical Skill
Always follow `skills/capcut-editor/SKILL.md`. It separates CapCut facts documented by CapCut (`[DOC]`), tool facts (`[TOOL]`), and unverified assumptions (`[UNVERIFIED]`); respect those labels.

## MCP Servers (4)
1. `computer-use` — default `rwarx/opencode-computer-use` (Windows, 36 `computer_*` tools), pinned to a reviewed commit in `requirements-desktop.txt`. Screenshots, window focus, mouse/drag/scroll, keyboard, waits. It reports failures as plain text starting with `ERROR (`, not as MCP errors. The alternative `open-computer-use` was evaluated and does not meet the requirements (no wait / active-window / focus tools); see `docs/SETUP_WINDOWS.md`. Not registered when setup ran with `-SkipDesktop` / `--no-computer-use`.
2. `media-tools` (`mcp_servers/media_tools_server.py`, 7 tools) — official-API stock video/music/SFX search, downloads resolved from the provider API by ID (music and SFX are kept apart by `media_type`), deduplication, file validation with an explicit `verification_level`.
3. `workflow-tools` (`mcp_servers/workflow_tools_server.py`, 13 tools) — project state (stages `1_understand_brief` … `9_export_verify`, then `10_completed`), evidence-gated operation ledger, `capture_screen`, screenshot diffing, export operation + verification, rollback.
4. `analysis-tools` (`mcp_servers/analysis_tools_server.py`, 28 tools) — the editing intelligence, CPU-only, no AI provider needed: reference-video analysis, footage indexing, paged contact sheets, annotation with inspection coverage, explainable clip selection, the editable edit plan, music/SFX evaluation and insertion, export critique. It never edits media and never touches CapCut.

## Hard Rules
- Never invent search results, download URLs, or asset metadata, and never substitute generated footage/music for curated media.
- Never assume fixed UI coordinates; take a fresh screenshot before clicking or dragging.
- Never mark an edit operation `verified` without evidence: a written description AND at least one screenshot/file saved inside the project (use `capture_screen`) taken after the action. The server enforces this.
- Never mark a project `10_completed` until `verify_export` succeeds on an export record, and (when the project requires an edit plan, the default) a passing `critique_export` of that export and the current plan revision exists. `verify_export` requires ffprobe, a stable file size, matching resolution, and (when ffmpeg is present) a full decode.
- Export provenance is recorded: `begin_export_operation(destination)` before exporting in CapCut (the destination is stored as structured data), verify that operation with a screenshot taken after the export, then `verify_export(export_operation_id=…)`. The screenshots must still exist inside the project and at least one must be captured after the exported file finished writing. The file must be at the recorded destination (or inside the recorded folder), written after the operation began, structurally valid, and not a copy of a source asset; otherwise it is rejected. A file that was not exported from CapCut in this project is registered with `provenance="external"` plus a note and needs `accept_external_export`; never present it as a CapCut export.
- Clip relevance to a subject comes only from annotations you wrote after looking at a shot, or from transcripts. Provider titles, descriptions, tags and filenames never qualify a clip. Never annotate a shot you have not looked at; use `mark_shots_inspected` for shots that show nothing relevant, and keep going until `get_annotation_coverage` reports `complete`.
- Sound effects are proposals: evaluate each (`evaluate_audio_asset` with `media_type="sfx"` and a `slot_time`), and add only accepted ones with `add_sfx_to_plan`; never place an effect over speech or use a non-commercially licensed one without the user's agreement. `add_sfx_to_plan` re-checks the final interval at insertion; an `allow_blocked` override needs an `override_reason` and is recorded in the plan.
- Media has a `verification_level` (`none | header | structure | decoded`). Only `structure`/`decoded` are `fully_verified`; leaving stage 3 with anything less needs an explicit `allow_partial_media`.
- Rolling back a stage invalidates the operations, export record and critique that depended on later stages. Do not reuse them.
- Overrides (`allow_unplanned`, `accept_unreviewed_edit`, `accept_external_export`, `allow_partial_media`) are recorded in the project. Use one only when the user agreed, and report it.
- A passing critique means "no measurable defect", not "good edit"; its `unverified` list (e.g. music vs speech balance) is yours to judge.
- A tool returning without error is not evidence that the UI changed. Look at a fresh screenshot.
- Do not claim CapCut automation works on a machine until `python -m adapters.diagnose` reports desktop control VERIFIED there AND the acceptance test in `docs/SETUP_WINDOWS.md` has been performed.
- Never enter credentials, accept purchases/licences, or use Pro-badged items without the user's explicit say-so.

## Setup and diagnostics
`docs/SETUP_WINDOWS.md`. Quick check: `python -m adapters.diagnose` (add `--skip-desktop` on machines without CapCut control). Tests: `python -m pytest tests -q`.
