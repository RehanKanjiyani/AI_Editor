# AI-Video-Editor — Windows Setup

This guide gets the four MCP servers (`computer-use`, `media-tools`, `workflow-tools`, `analysis-tools`) connected to Claude Code on Windows, checks that desktop control works, and ends with an acceptance test you perform against a real CapCut Desktop.

> **Status honesty.** The servers, workflow ledger, analysis stack, tests and diagnostics were verified on Linux (generated test media; FFmpeg renders stand in for CapCut exports). The desktop-control backend (`rwarx/opencode-computer-use`) only runs on Windows and has **not** been run against a real desktop or CapCut by the author. Treat desktop control as *unverified on your machine* until both `python -m adapters.diagnose` says `Desktop control: VERIFIED` **and** you have completed the acceptance test below.

## 1. Prerequisites

| Need | Notes |
|---|---|
| Windows 10/11 | Desktop control is Windows-only. |
| Python 3.10+ | `python --version`. Tick "Add to PATH" in the installer. |
| Git | Required: the desktop backend is installed from a pinned GitHub commit. |
| FFmpeg (`ffprobe`, `ffmpeg`) | Needed for media/export verification and all analysis (frames, audio levels). Without ffmpeg, media is only header-checked and analysis tools return an actionable error. `winget install Gyan.FFmpeg`, then reopen the terminal. Or set `FFPROBE_PATH` / `FFMPEG_PATH`. |
| CapCut Desktop | Installed and signed in by you. The agent never enters credentials. |
| Claude Code | See the Claude Code docs for installation. |

No paid API is required. Stock-media API keys are optional (section 3).

## 2. Quick start (script)

From PowerShell, in the repo folder:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1
```

Options: `-SkipDesktop` (don't install the computer-use backend, don't register it in `.mcp.json`, and run `diagnose --skip-desktop`; the other three servers still work, but CapCut cannot be operated until you re-run without it), `-SkipConfig` (don't write agent configs), `-OpenCode` (also write an OpenCode config), `-PythonExe py -PythonArgs -3.12` (choose the interpreter).

The script creates `.venv`, installs `requirements.txt` and `requirements-desktop.txt`, copies `.env.example` to `.env`, writes `.mcp.json` and links the skill, then runs `python -m adapters.diagnose`. It has not been executed by the author (no PowerShell available); if a step fails, use the manual steps below and report the error.

## 3. Manual setup

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m pip install -r requirements-desktop.txt   # pinned rwarx commit, needs git
copy .env.example .env
```

### Environment variables (all optional)

Set them in `.env` (loaded automatically by the servers) or in the system environment.

| Variable | Purpose |
|---|---|
| `AIVE_WORKSPACE_DIR` | Where projects and downloads live. Default: `workspace/` in the repo. Spaces in the path are fine. |
| `FFPROBE_PATH`, `FFMPEG_PATH` | Explicit binaries if not on `PATH`. |
| `PEXELS_API_KEY`, `PIXABAY_API_KEY` | Stock video search. |
| `FREESOUND_API_KEY` | Sound-effect search (preview-quality). |
| `JAMENDO_CLIENT_ID` | Music search (Creative Commons). |
| `AIVE_SEARCH_CACHE_TTL_SECONDS`, `AIVE_HTTP_TIMEOUT_SECONDS` | Tuning. |
| `AIVE_MAX_DOWNLOAD_MB` | Download size cap (default 1024). |
| `AIVE_MCP_BACKEND` | Force `mcpserver`, `fastmcp` or `fallback` server implementation. Leave empty for auto. |

### Optional analysis extras (CPU only)

```powershell
python -m pip install -r requirements-optional.txt
```

`faster-whisper` (transcription; use the tiny/base model on an i5 + 32 GB machine) and `rapidocr-onnxruntime` (on-screen text). Neither is required. Without them, `analysis_status` says so, `transcribe_clip` returns an actionable error (use `import_transcript` with an SRT instead), and the critique reports text checks as *unverified*. Only the not-installed path was tested by the author. No GPU is used; a GT 710 is irrelevant.

Without provider keys `media-tools` still starts; searches for that provider return a clear error and you can place your own files in the workspace instead.

## 4. Connect to Claude Code

### 4.1 Generate the config

```powershell
python adapters\setup_agents.py --target claude
```

This writes `.mcp.json` in the repo root (`mcpServers` with `computer-use`, `media-tools`, `workflow-tools`, `analysis-tools`, each `type: "stdio"`, using your venv Python; `computer-use` is omitted with `--no-computer-use`) and links the skill at `.claude\skills\capcut-editor`. Preview without writing: add `--dry-run`. If symlinks are not permitted the skill is copied instead (re-run after editing the skill).

### 4.2 Alternative: add servers by hand

Documented syntax (Claude Code MCP docs): options go **before** the server name; everything after `--` is the server command.

```powershell
claude mcp add --transport stdio --scope project media-tools -- C:\path\to\.venv\Scripts\python.exe C:\path\to\AI-Video-Editor\mcp_servers\media_tools_server.py
claude mcp add --transport stdio --scope project workflow-tools -- C:\path\to\.venv\Scripts\python.exe C:\path\to\AI-Video-Editor\mcp_servers\workflow_tools_server.py
claude mcp add --transport stdio --scope project analysis-tools -- C:\path\to\.venv\Scripts\python.exe C:\path\to\AI-Video-Editor\mcp_servers\analysis_tools_server.py
claude mcp add --transport stdio --scope project computer-use -- C:\path\to\.venv\Scripts\python.exe -m opencode_computer_use
```

Quote paths containing spaces. If your Claude Code version differs, run `claude mcp add --help`.

### 4.3 Verify the connection

```powershell
claude mcp list
claude mcp get workflow-tools
```

Start `claude` in the repo folder. Project-scoped servers from `.mcp.json` require your approval in interactive sessions. Inside the session run `/mcp` and confirm all four are connected (three if you skipped desktop control), then ask it to call `environment_status`.

`CLAUDE.md` imports `AGENTS.md`, so the hard rules load automatically.

### 4.4 Load the skill

The skill is `skills/capcut-editor/SKILL.md`, exposed through `.claude\skills\capcut-editor`. Ask Claude to "use the capcut-editor skill", or check that it is listed in the session's skills.

## 5. OpenCode (separate config format)

```powershell
python adapters\setup_agents.py --target opencode                       # current schema: mcp.servers.<name>
python adapters\setup_agents.py --target opencode --opencode-schema v1  # legacy flat mcp.<name>
```

The current OpenCode docs use `mcp.servers.<name>` with `type: "local"`, `command` (array), `environment`, and `disabled`. The generator sets `codemode: false` so screenshot tools are exposed directly. Claude Code and OpenCode configs are independent files; use `--target both` for both.

## 6. Why this desktop-control backend

| Option | Verdict |
|---|---|
| `rwarx/opencode-computer-use` (default) | Windows, MIT, 36 tools incl. screenshot, window list/focus/wait, mouse drag/scroll, hotkeys, waits. Source reviewed (no subprocess/network calls). **Caveats:** very new, single author, no stars; failures come back as text starting `ERROR (`, not MCP errors; cannot save screenshots to disk (we add `capture_screen`); pinned to commit `846ecfe`. |
| `open-computer-use` (npm) | Probed on Linux: lacks wait, active-window and focus tools. Not sufficient. |
| `Windows-MCP` (PyPI) | Needs Python ≥ 3.14, has telemetry and PowerShell/Registry/file tools (larger attack surface). Not chosen. |
| Claude Code built-in computer use | CLI is macOS-only; the Desktop app supports Windows on paid plans. A valid alternative if you have it; the skill's loop still applies. |

Swap backend: `--computer-use open-computer-use`, or give your own command (must be the last option): `--computer-use-cmd C:\py\python.exe -m your_module`.

## 7. Diagnose

```powershell
python -m adapters.diagnose                 # everything
python -m adapters.diagnose --json          # machine-readable
python -m adapters.diagnose --skip-desktop  # no desktop/capture checks; prints "Desktop control: SKIPPED by request", exit 0
python -m adapters.diagnose --window CapCut # window title to look for
```

Open CapCut first. It checks Python, dependencies, ffprobe/ffmpeg, workspace, the three project MCP servers (exact tool sets plus a sample call), config files, screen capture, and then a read-only live desktop check: handshake, every tool the skill uses is present (including `mouse_move`, `mouse_position`, `mouse_down`, `mouse_up`), a read-only `mouse_position` call works, screenshot decodes and isn't blank, a window titled CapCut exists, active-window query, wait, focus. It never clicks or types.

Reading the output: `PASS` / `FAIL` / `SKIP` (with reason). The last line is `Desktop control: VERIFIED` only if every live check passed; anything else is `NOT VERIFIED` (including SKIPPED). It never reports verified from a partial check. Exit code is 1 on any FAIL. On non-Windows, desktop checks SKIP.

## 8. Acceptance test in CapCut (manual, required)

Run this with the agent on a throw-away project. Do not trust automation until every step passes.

1. **Focus and screenshot.** Agent focuses CapCut and returns a screenshot; `capture_screen` saves it; you confirm it shows CapCut.
2. **Calibration.** Agent moves the mouse to a visible UI element and confirms with `mouse_position` that coordinates match what you see (checks DPI scaling / multi-monitor).
3. **Click + diff.** Agent clicks a Media-bin tab (e.g. Audio), then `verify_ui_change` on that region shows a change.
4. **Scroll.** Agent scrolls the media list; fresh screenshot shows movement.
5. **Import.** Create project, Ctrl+I, import `tests\fixtures\tiny_av.mp4`; clip appears in the bin.
6. **Drag.** Drag the clip to the timeline; it appears on a track.
7. **Split.** Move the playhead, press Ctrl+B; the clip is split.
8. **Undo.** Ctrl+Z restores the single clip.
9. **Export.** Export a small MP4 into the project's `exports\` folder (CapCut's default export path is not documented; choose it explicitly).
9a. **Begin the export record.** Before clicking Export call `begin_export_operation`; after the export finishes, capture a screenshot and verify that operation.
10. **Verify export.** Call `verify_export(export_operation_id=...)` with the resolution you selected. It must report ffprobe metadata, stable size, matching resolution, decode OK, and provenance `capcut_export`.
11. **Critique.** Call `critique_export`. Read every issue and the `unverified` list. Confirm the planned cut times match what you see in the preview; adjust the thresholds in `core/critique.py` if the content-match check is wrong on real footage.

**Pass:** every step has a `verified` operation in `get_project_state` with screenshot evidence, and the project can advance to `10_completed`. Record which steps failed and the exact tool output; those are the real remaining work.

## 9. Tests

```powershell
python -m pytest tests -q
```

Expected: all pass on a machine with ffprobe/ffmpeg. Without them, ffprobe-dependent tests skip with an explicit reason (they are not counted as passes). Tests use genuine tiny MP4s in `tests\fixtures` (regenerate with `python tests\fixtures\make_fixtures.py`, requires ffmpeg). `tests\fake_desktop_server.py` is a **simulation** of the desktop server for protocol tests; it proves nothing about CapCut.

## 10. Troubleshooting

| Symptom | Fix |
|---|---|
| `/mcp` shows a server failed | Run the command from `.mcp.json` in a terminal; read stderr. Confirm the venv Python path. |
| `ffprobe not found` | Install FFmpeg or set `FFPROBE_PATH`. |
| Tool returns text starting `ERROR (` | That is the desktop backend failing; it is not a success. Take a fresh screenshot and retry or recover per the skill. |
| Screenshots blank/black | Run CapCut un-minimised on the primary monitor; check GPU/overlay capture issues; diagnose flags blank frames. |
| Clicks land off-target | Display scaling or multi-monitor offset: repeat acceptance step 2. |
| Click does nothing | CapCut may not have focus or run elevated; run both at the same privilege level. |
| `pip install` of desktop backend fails | Needs git on `PATH`; `-SkipDesktop` to continue with the other servers. |
| `advance_workflow_stage` refuses to leave stage 3 | No approved edit plan (`build_edit_plan`, `approve_edit_plan`) or partially verified media (`verification_level` is `header`: install ffmpeg, re-verify). |
| `verify_export` says the file is not at the recorded destination | The path given to CapCut's export dialog must match what you passed to `begin_export_operation` (a file path, or the folder CapCut writes into). Record a new operation with the right destination. |
| `select_clips` returns nothing and says metadata does not count | No shot has an annotation or transcript for the subject. Page through `make_contact_sheet`, `annotate_footage` / `mark_shots_inspected`, check `get_annotation_coverage`, select again. |
| `verify_export` says evidence is missing, outside the project, or captured before the file finished writing | Wait for CapCut to report the export finished, `capture_screen`, then `verify_edit_operation` on the export operation with the new file, and verify again. |
| `add_sfx_to_plan` refuses | The evaluation recorded a blocker (speech overlap, non-commercial licence), the file is missing, or the time/trim is outside the edit/sound. Read the message; choose another sound or time. |
| Cannot complete the project | Needs a verified export record and a passing critique of that export and the current plan revision. After a rollback the old ones are invalidated on purpose; export and critique again. |
| `verify_export` says provenance problem | No `begin_export_operation` with screenshot evidence, file older than that operation, or the file is a copy of a source asset. A genuinely external file: `provenance="external"` + note. |
| Analysis tool says ffmpeg missing / feature unavailable | Install FFmpeg or set `FFMPEG_PATH`; `analysis_status` lists which optional extras are installed. |
| Analysis is slow | It samples small grayscale frames on the CPU; shorten the reference or index fewer clips at a time. |
| Tool schemas all `string` | Server fell back to the built-in implementation; check `AIVE_MCP_BACKEND` and `pip show mcp`. |

## 11. Known limitations

- Desktop control and every CapCut behaviour in the skill are untested on a real Windows/CapCut install by the author.
- Items in the skill labelled `[UNVERIFIED]` come from memory, not CapCut documentation.
- The agent cannot hear audio; audio decisions need your listening. Analysis measures tempo, loudness, clipping and silence only; music-vs-speech balance is always reported as unverified.
- Shot/cut/transition detection and the critique's content-match threshold were tuned on synthetic media only. CapCut's own transition names are not assumed; the plan records them once observed.
- Semantic understanding of footage comes from annotations written after viewing contact sheets, so it is as good as that viewing; filenames and provider titles are not trusted.
- Pro-badged CapCut features and licence/purchase prompts need your decision.
- The backend is young; its pinned commit should be re-reviewed before upgrading.
