# AI-Video-Editor

An AI agent that makes short-form edits in the real **CapCut Desktop** on Windows by operating it through screenshots, mouse and keyboard. Four MCP servers support it:

| Server | Purpose |
|---|---|
| `computer-use` | Desktop control backend (Windows only; third-party, pinned commit) |
| `media-tools` | Stock video / music / SFX search and download from official APIs, validation, attribution |
| `workflow-tools` | Staged workflow, evidence-gated operation ledger, export provenance + verification, rollback |
| `analysis-tools` | Reference and footage analysis, explainable clip selection, edit plan, music/SFX fit, export critique |

FFmpeg is used only to inspect, analyse and verify files. It never renders the edit. CapCut does.

## How a project runs

1. Analyse a reference video (pacing, cuts, transitions, tempo, key moments) and index your footage (shots, thumbnails, quality flags, duplicates, speech).
2. The agent pages through contact sheets covering every shot, annotates what it actually sees (or marks shots as inspected with nothing relevant), and selects clips with a score it can explain. Only those annotations or transcripts can make a clip relevant to a subject; provider titles and filenames cannot.
3. It builds an editable, versioned **edit plan** (clips, trims, order, transitions, music, SFX, text; every revision is validated and atomic), evaluates music and each sound effect for fit, timing, overlap and licence, and the plan is approved.
4. It carries the plan out in CapCut step by step, with a screenshot as evidence for each operation.
5. It exports from CapCut to a destination recorded beforehand, the export is verified (ffprobe, stable size, decode, recorded destination, timestamp, verified operation with screenshot evidence), then **critiqued** against the plan; blocking issues loop back to a correction stage.

Design points: CPU-only (target: i5 10th gen, 32 GB, no usable GPU), no paid service, no required AI provider (semantic understanding comes from annotations the agent writes after viewing images; transcription and OCR are optional extras).

## Documents

- Setup, Claude Code / OpenCode connection, diagnostics, acceptance test, troubleshooting: [docs/SETUP_WINDOWS.md](docs/SETUP_WINDOWS.md)
- MCP tools reference: [docs/MCP_TOOLS.md](docs/MCP_TOOLS.md)
- Agent rules: [AGENTS.md](AGENTS.md) (`CLAUDE.md` imports it)
- Operating manual for the agent: [skills/capcut-editor/SKILL.md](skills/capcut-editor/SKILL.md)

## Quick start (Windows)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1
python -m adapters.diagnose
```

No CapCut control wanted (analysis, planning, media only)? Add `-SkipDesktop`. Optional analysis extras: `python -m pip install -r requirements-optional.txt`.

## Status (read before relying on it)

- **Tested (Linux, Python 3.13, ffmpeg present):** `python -m pytest tests -q` covers the servers (real MCP client handshakes), workflow gates, verification levels, rollback invalidation, Freesound music/SFX separation, the analysis stack on generated media, selection, planning, audio fit and critique.
- **Not tested:** desktop control against a real Windows desktop and CapCut, `scripts/setup_windows.ps1`, transcription and OCR paths with the extras installed, real CapCut export behaviour. Tests that "export" use an FFmpeg render as a **stand-in** for a CapCut export; they prove the verification logic, not CapCut.
- Thresholds (cut detection, content match in the critique) were tuned on synthetic media only; expect to adjust them on real footage.
- Audio balance (music vs speech) and taste cannot be judged by the analysis; the critique lists them as unverified.

Follow the acceptance test in the setup guide before trusting automation on your machine.
