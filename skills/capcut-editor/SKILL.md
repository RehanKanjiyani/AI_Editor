---
name: capcut-editor
description: Make a short-form edit in the real CapCut Desktop app on Windows. Analyse a reference and the footage, choose clips, write an approved edit plan, carry it out in CapCut through screenshots, mouse and keyboard (computer-use MCP), export, and critique the export against the plan, with screenshot evidence gating every claim of success.
---

# CapCut Desktop Editor — operating manual

You edit inside the real CapCut Desktop window, like a human editor: look at the screen, act, look again.
FFmpeg/ffprobe are allowed only to *inspect and validate* files. Never render, cut or compose video with them,
never write timeline/project files by hand, never generate footage, music or sound effects.

## 0. How to read this manual

Every CapCut fact carries a label. Treat the label as an instruction about how much to trust it.

| Label | Meaning | What you do |
|---|---|---|
| **[DOC]** | Stated on CapCut's official desktop tutorial (capcut.com/resource/capcut-desktop-tutorial), checked 2026-12-17 | Use it, but still confirm with a screenshot; builds and layouts change |
| **[TOOL]** | Read from the computer-use server's source at the pinned commit | Reliable about the tool API, says nothing about CapCut |
| **[UNVERIFIED]** | Common knowledge, community sources, or editorial taste; not confirmed on this machine | Look first. Do not act on it blindly. Say so in your report if you relied on it |

Nothing in this manual has been exercised against a running CapCut by the project authors. The first session on a
real machine is also the first real test: log what differs from this manual.

## 1. Your tools

**computer-use** (rwarx/opencode-computer-use) **[TOOL]**. All tools are prefixed `computer_`.

| Need | Tool | Notes |
|---|---|---|
| See the screen | `computer_screenshot(monitor=0, region=None, scale=1.0, jpeg=False)` | Returns a text header plus the image. Read the header: it tells you the coordinate space |
| Monitors / windows | `computer_list_monitors`, `computer_list_windows`, `computer_get_active_window` | |
| Focus / arrange | `computer_focus_window(target)`, `computer_maximize_window`, `computer_restore_window` | `target` is a title substring or id |
| Pointer | `computer_mouse_move`, `computer_mouse_position`, `computer_mouse_click(x,y,button)`, `computer_mouse_double_click` | click/drag/scroll return a screenshot by default (`screenshot_after=True`) |
| Drag | `computer_mouse_drag(from_x,from_y,to_x,to_y)`; fallback `computer_mouse_down` → `computer_mouse_move` → `computer_mouse_up` | Use the fallback when the one-shot drag is ignored |
| Scroll | `computer_mouse_scroll(x,y,clicks,horizontal)` | |
| Keyboard | `computer_key(key)`, `computer_hotkey(keys=[...])`, `computer_type(text, use_clipboard)` | Use `use_clipboard=True` for long paths or non-ASCII text |
| Wait | `computer_wait(seconds)`, `computer_wait_for_window(title, timeout)`; `computer_wait_for_text`, `computer_find_text`, `computer_click_text` need the optional OCR extra | |

**Failures arrive as ordinary text starting with `ERROR (`, not as MCP errors. Read every result.** [TOOL]

**workflow-tools** (this repo): `environment_status`, `init_edit_project`, `get_project_state`, `advance_workflow_stage`,
`capture_screen`, `record_edit_operation` (takes `plan_item`), `verify_edit_operation`, `record_operation_recovery`, `verify_ui_change`,
`begin_export_operation`, `verify_export`, `audit_project_workspace`, `list_edit_projects`.

**analysis-tools** (this repo; the editing intelligence, needs ffmpeg/ffprobe, CPU only, no AI provider required):
`analysis_status`, `analyze_reference_video`, `get_reference_profile`, `index_footage`, `get_footage_index`, `make_contact_sheet`,
`annotate_footage`, `mark_shots_inspected`, `get_annotation_coverage`, `import_transcript`, `transcribe_clip`, `search_footage`, `select_clips`, `build_edit_plan`, `get_edit_plan`,
`validate_edit_plan`, `revise_edit_plan`, `approve_edit_plan`, `get_capcut_steps`, `suggest_music`, `evaluate_audio_asset`,
`add_music_to_plan`, `suggest_sfx_slots`, `suggest_sfx`, `add_sfx_to_plan`, `critique_export`, `apply_critique_corrections`, `get_critique`.
These tools never edit media or touch CapCut. They decide *what* to build and check *what came out*; you build it in CapCut.

**media-tools** (this repo): `list_media_providers`, `search_videos`, `search_audio`, `get_asset_info`, `download_asset`,
`list_workspace_assets`, `verify_media_file`. Needs the optional free API keys in `.env`. If none are set, ask the
user for media files; never invent search results or URLs.

## 1b. Plan before you touch CapCut (stages 1-3)

The project requires an approved edit plan before CapCut work starts (`init_edit_project` default `require_edit_plan=true`;
`advance_workflow_stage` refuses to leave `3_collect_organize` without one). Overrides exist (`allow_unplanned`) and are recorded in `accepted_risks`: do not use them silently.

1. **Reference (optional but preferred).** `analyze_reference_video` -> style profile: shot lengths, cuts/min, pacing trend, transitions, tempo, key moments, on-screen text *only if the OCR extra is installed* (the result says when it is not). The numbers in `editing_targets` drive selection and planning.
2. **Collect** footage and audio with media-tools (see C2). Check `fully_verified` / `verification_level`: `header` means the file was only sniffed (no ffprobe); you cannot advance past stage 3 with such assets unless you pass `allow_partial_media` knowingly.
3. **Index.** `index_footage` -> shots, thumbnails, flags (`black`, `too_dark`, `overexposed`, `blurry`, `static`, `too_short`), duplicate shots, audio presence. Silent clips and unknown durations are handled and reported in `limitations`.
4. **Look at every shot, then annotate.** Work through the footage page by page: `make_contact_sheet(clip_id=None, page=1)` covers the whole project (or pass a `clip_id`); every shot gets a tile labelled with its clip id, shot number and source-time range, and the response gives `next_page`/`next_call` until `next_page` is null. *Look at each image*, then call `annotate_footage(clip_id, shot_index=N, description=...)` for what you actually see (subjects, actions, framing good/ok/poor); an identical annotation is not stored twice, and `annotation_id=` corrects an earlier one. For shots that show nothing relevant call `mark_shots_inspected(clip_id, [indexes], note)`: that is "looked at, nothing useful", which is different from "never looked at". Repeat with `only_uninspected=true` (always page 1) until `get_annotation_coverage` says `complete`. Never describe a shot you did not look at, and never turn sharpness/brightness numbers into a description. If you have speech, `import_transcript` (SRT or segments) or `transcribe_clip` (only if faster-whisper is installed); speech does not count as having looked at the shot.
5. **Select.** `select_clips(subject, target_duration)`. Relevance comes from annotations/transcripts only; a file called `dog.mp4`, a provider title/description/tags, or a download listing is never evidence and cannot make a shot eligible (`eligibility` is `content_evidence`, `metadata_only` or `no_evidence`; metadata only nudges the order of shots that already have evidence). If nothing qualifies you get a warning, not a guess: annotate, then select again. Read each candidate's `components`, `reasons` and `warnings`; read `skipped` and the shortfall warnings; annotate more or collect more rather than accepting weak picks.
6. **Audio.** `suggest_music` -> `evaluate_audio_asset` (downloads the preview from the provider by id and measures tempo, loudness, clipping, cut-on-beat fit) -> `add_music_to_plan`. `suggest_sfx_slots` proposes sparse effect positions (never inside speech). For each slot you want: `suggest_sfx(slot_time)` (search + metadata ranking, nothing added), `evaluate_audio_asset(media_type="sfx", slot_time=...)` (downloads the preview, measures it, scores character / duration / timing / speech-and-music overlap / repetition / licence, and proposes placement, trim and volume plus `blockers`), then `add_sfx_to_plan` only for the ones you accept (the final interval is re-checked at insertion against dialogue, voiceover and unmuted clip audio, so a custom `timeline_start` cannot put an effect over speech; a blocked sound or position needs `allow_blocked` AND an `override_reason` after your review, and both are recorded on the plan item). It creates a draft plan revision that needs re-approval; its CapCut steps appear in `get_capcut_steps`. Roles are strict: music, sfx, dialogue, voiceover; dialogue/voiceover cannot come from stock assets. Keep the attribution that the plan records.
7. **Plan.** `build_edit_plan`, then `validate_edit_plan`. Fix errors with `revise_edit_plan` (atomic ops; each revision returns to draft and shows the CapCut steps for the change). Warnings are advice, read them. `approve_edit_plan` only when you agree with it.

## 2. The action loop and what counts as evidence

Every meaningful action follows the same loop. Do not batch several unobserved actions.

1. **Observe**: `computer_screenshot`. Locate the target *in this screenshot*. Never reuse coordinates from memory or from an earlier screenshot, and never assume a position from this manual.
2. **Check focus** before keys or typing: `computer_get_active_window` must show CapCut (or the file dialog CapCut opened). Typing into the wrong window is the most damaging mistake available to you.
3. **Act**: one action.
4. **Wait**: `computer_wait` 0.5–1.5 s (longer for dialogs, imports, exports).
5. **Observe again** and compare against what you expected.
6. **Record**: `record_edit_operation(status="executed_unverified")`.
7. **Capture evidence**: `capture_screen(project_id, label)` *after* step 6. It saves a real PNG into the project and returns `relative_path`, `appears_blank`.
   If `appears_blank` is true (locked screen, minimised remote desktop) it proves nothing: fix the screen first.
8. **Verify**: only if the screenshot you just looked at shows the expected result, call
   `verify_edit_operation(project_id, operation_id, evidence="<what is visible>", evidence_files=[relative_path])`.
   The server rejects missing, empty, outside-project, corrupt, or older-than-the-action files.
   For "something should have changed", `verify_ui_change(before, after, region=[l,t,r,b], project_id=...)` gives a pixel-level second opinion.
   Limit the region to the area that should change; a ticking clock or moving cursor elsewhere is not evidence.

A successful tool return is **not** evidence. Evidence is what you can *see* in a fresh screenshot. If you did not look, do not verify.
If the result is ambiguous, say so and retry or ask; do not round it up to "done".

**Coordinates [TOOL, partly].** Click/drag coordinates must be in the space of the screenshot you are looking at (same `monitor`,
same `scale`). If you pass `scale` other than 1.0 or a non-default `monitor` to the screenshot, pass the matching `monitor` to the
click. Calibrate once per session (see C0) and again if the window moves, DPI changes, or a click lands off-target.

**Pro badges [DOC].** CapCut marks some effects, caption styles and tools with a Pro badge. Do not use badged items unless the user
said they have Pro. Free accounts export fine when every asset is free. If a purchase, sign-in or licence dialog appears, stop and ask the user.

## 3. Checkpoints (do not skip; each needs evidence)

**C0 — Environment and control.**
- `environment_status`: if `ffprobe` is null, say so now; export verification will fail without it.
- `computer_list_monitors`, `computer_list_windows`: find the CapCut window. If CapCut is not running, ask the user to start it and sign in. You do not handle credentials.
- `computer_focus_window("CapCut")` then `computer_get_active_window`: must name CapCut.
- `computer_maximize_window` for CapCut, then a fresh screenshot.
- Calibrate: pick a visible, harmless target, compute its centre from the screenshot, `computer_mouse_move` there, then `computer_mouse_position`. If the reported position is more than a few pixels from your target, your coordinate space is wrong: re-read the screenshot header, retry with `monitor`/`scale` defaults, and do not click anything until it matches.
- Evidence: one `capture_screen` showing CapCut maximised.

**C1 — Project record.** `init_edit_project(name, brief, aspect_ratio, target_resolution, target_fps, target_duration_seconds)` (gates on: see section 1b).
The target resolution is later enforced on the export. Pick it from the brief, not from CapCut's default.

**C2 — Collect media (stages 2–3).** `search_videos` / `search_audio`, choose deliberately by title, duration, orientation, licence; `download_asset`
by `provider` + `provider_id` (URLs you pass are ignored on purpose); then `list_workspace_assets` and `audit_project_workspace`.
Record licence/author of what you use. Freesound results are provider *previews* (MP3/OGG), not originals.

**C3 — Create the CapCut project (stage 4).**
- Layout **[DOC]**: Media & Tools bin top-left (Media, Audio, Text, Captions, Effects, Transitions, Filters, Stickers); Player top-centre (timecode, ratio, zoom/fit); Inspector top-right (appears after you click a clip; Video/Audio/Transform/Adjust, or Project Settings with nothing selected); Timeline along the bottom.
  Confirm this against the screenshot; if the layout differs, trust the screenshot.
- Home screen **[DOC]**: "New project" → "Create project". Then **Project Settings** (right side) **[DOC]**: aspect ratio, frame rate (30 or 60 fps), resolution (1080p / 2K / 4K), proxy toggle.
- Set values to match C1. Evidence: screenshot where the settings you chose are legible, and the Player shows the right ratio. `advance_workflow_stage(..., capcut_project_name=...)`.

**C4 — Import (stage 5).**
- Ctrl+I or the Import button in the Media bin **[DOC]**. A native Windows file dialog opens **[UNVERIFIED]**: confirm it with a screenshot.
- Put the absolute folder path in the dialog's file-name field with `computer_type(..., use_clipboard=True)` and press Enter to enter the folder; then select the files (click first, Shift+click last, or Ctrl+A inside the list) and confirm with Open **[UNVERIFIED mechanics]**. Take a screenshot at each step.
- Evidence: the Media bin shows one thumbnail per file. Count them against `list_workspace_assets`. Missing or greyed-out clips mean an unsupported file: record it, do not pretend.

**C5 — Build the edit (stage 6).** Work in small steps; verify each. Follow `get_capcut_steps`: each step names the plan item and the observation that must be visible
before it counts. Record each with `record_edit_operation(..., plan_item="c3")`, capture evidence, then `verify_edit_operation`. Take in/out points, order and timeline positions from the plan, not from memory.
If CapCut's UI does not match what a step expects (different panel, missing option, a dialog you did not expect), stop, screenshot, record the uncertainty and recover; do not continue with destructive actions (delete, replace, ripple edits) until a fresh screenshot confirms the state.
- *Place a clip*: drag its thumbnail from the Media bin onto the timeline (`computer_mouse_drag`; fall back to down/move/up) **[UNVERIFIED which gesture CapCut prefers, try the drag first]**. Evidence: a clip segment appears on the track at the drop position.
- *Move the playhead*: click the timeline ruler, then read the timecode in the Player **[DOC: timecode is shown there]**. Fine-tune with arrow keys **[DOC: frame step]**. Do not trust where you clicked; trust the timecode.
- *Split* at the playhead: select the clip, Ctrl+B **[DOC]** (Ctrl+Shift+B splits all unlocked tracks **[DOC]**). Evidence: two segments with a cut line at the playhead.
- *Trim*: Q / W ripple-trim to the playhead **[DOC]**, or drag a clip edge **[UNVERIFIED]**. Evidence: clip length changed (compare timeline before/after, or Inspector duration).
- *Delete*: select, Delete **[DOC]**; Ctrl+Shift+D deletes and closes the gap **[DOC]**. Evidence: segment gone, no unintended gap.
- *Rearrange*: drag segments along the track. Evidence: order matches the plan. Check magnet/snapping/linkage toggles at the timeline toolbar **[UNVERIFIED names]** if clips jump or other tracks move.
- *Select/blade modes*: A / B **[DOC]**. Confirm the cursor/toolbar state in a screenshot before relying on a mode.
- *Fit/zoom timeline*: Shift+Z fits **[DOC]**; Ctrl++ / Ctrl+- zoom **[DOC]**. Use before judging the whole edit.

**C6 — Audio.**
- Import music/SFX the same way as video (Import in the Media bin) **[UNVERIFIED that the Media bin accepts audio; CapCut normally does]**, then drag to a lane below the video track.
- Levels live in the Inspector's Audio section **[DOC: Inspector has Audio]**. You **cannot listen**. You can verify only what is visible: the number in the Inspector, the waveform, the clip length/position, and that nothing runs past the last video frame. Do not claim a mix "sounds right".
- Editorial starting points, **[UNVERIFIED]** taste not CapCut facts: music about −18 to −24 dB under speech and −10 to −14 dB in montage; SFX −12 to −6 dB; fades 0.5–1.5 s in and 1.0–2.5 s out. Mute scratch audio on B-roll.
- Note: Loudness normalisation and Enhance voice are Pro **[DOC]**.

**C7 — Transitions and effects.** Transitions and Effects tabs are in the Media & Tools bin **[DOC]**. Before applying, zoom the screenshot on the thumbnail and look for a Pro badge **[DOC]**. Drag a transition onto the cut **[UNVERIFIED gesture]**.
Evidence: transition marker on the cut in the timeline; scrub the playhead across it and screenshot the Player.

**C8 — Preview (stage 7).** Optionally export a *draft* (low effort) and run `critique_export(export_path=...)` early: it is far more reliable than sampled screenshots. Space plays/pauses **[DOC]**. You cannot watch motion, so sample: place the playhead at planned timestamps and screenshot the Player. Check: first frame is the intended hook, no black frames/gaps on the timeline (fit with Shift+Z), total length matches the brief, text stays inside safe areas, nothing past the end.
`advance_workflow_stage` to `7_preview_evaluate`, and loop back to `8_refine_corrections` when anything fails (looping back clears export verification on purpose).

**C9 — Export and critique (stage 9).**
- Call `begin_export_operation(project_id, destination)` BEFORE clicking Export. Afterwards capture the export-finished screenshot and `verify_edit_operation` it. A video file alone is not proof of a CapCut export.
- Export button, or Ctrl+E **[DOC]**. The dialog offers resolution, bit rate (Lower/Recommended/Higher/Customised), H.264 codec, MP4 or MOV, frame rate **[DOC]**.
- The save-folder field **[DOC: not stated; read it from the screenshot]**. Set it to the project's exports folder: `<workspace_dir>/projects/<project_id>/exports` (`workspace_dir` from `environment_status`). Choose MP4/H.264 and the resolution and frame rate from C1.
- If the dialog flags Pro assets or asks to upgrade, close it, remove the badged items, retry **[DOC: Pro items are flagged at export]**.
- Start the export. Poll with `computer_wait` and screenshots until an export-finished state is visible. Do not hard-code the finish message **[UNVERIFIED wording]**.
- Then `verify_export(project_id, <absolute path>, export_operation_id=<id from begin_export_operation>, ...)`. It needs ffprobe, waits for the file size to stop changing, checks streams, duration and exact resolution, decodes the whole file when ffmpeg is present, and checks provenance (operation with screenshot evidence, file written after it, not a copy of a source asset). Read `problems` if it fails.
  A file you did not export from CapCut in this project can be registered with `provenance="external"` and an `external_note`; completing then needs `accept_external_export=true` and the project keeps saying it is external.
- **Critique.** `critique_export(project_id)` measures the export against the plan: duration/resolution/aspect, each planned cut time, unplanned cuts, whether each planned moment really appears (perceptual match to the source), black frames and gaps, freezes, pacing, audio missing/clipping/loudness/silence, text (OCR only if installed). A success here means no measurable defect, not that the edit is good; read the `unverified` list (e.g. music-vs-speech balance) and judge those yourself from the preview.
- **Correct.** For each blocking issue: `apply_critique_corrections` (mechanical plan fixes + the CapCut steps for exactly that change) and/or fix by hand per the issue's `capcut_hint`. Roll back with `advance_workflow_stage` to `8_refine_corrections` (this invalidates the old export and critique on purpose), perform the steps, re-export (`begin_export_operation` again), `verify_export`, `critique_export` again. Repeat until nothing blocking remains.
- Only then `advance_workflow_stage` to `10_completed`. With a required plan this needs a passing critique of *this* export and the *current* plan revision (`accept_unreviewed_edit` overrides, recorded). If you override anything, say so in the final report.

## 4. Recovery

| Symptom | Likely cause | Do |
|---|---|---|
| `ERROR (...)` text from a tool | Tool-level failure | Read the message; fix the cause; do not continue as if it worked |
| Click had no visible effect | Wrong coordinates, window moved, UI still loading, modal dialog | Fresh screenshot, re-locate, `computer_wait`, check for a dialog; re-run calibration (C0) |
| Keys typed letters / did nothing | A text box had focus, or wrong window | `computer_key("escape")`, click an empty timeline area, re-select the clip (check its highlight), confirm active window, retry |
| Drag ignored | Drag too fast | Use `computer_mouse_down`, then `computer_mouse_move` in two or three steps with short waits, then `computer_mouse_up` |
| Clips shifted unexpectedly | Magnet/linkage toggles, ripple delete | Ctrl+Z **[DOC]**, screenshot to confirm the undo, inspect the timeline toggles |
| Preview black or frozen | Playback/decoding problem **[UNVERIFIED cause]** | Wait, scrub, restart playback; look in CapCut's settings for hardware encode/decode options and toggle one at a time, screenshot each change |
| Screenshot blank / `appears_blank` | Locked screen, minimised remote session | Ask the user to unlock/restore the session; do not proceed |
| Pro/paywall/sign-in dialog | Pro item used | Close, replace with a free item, or ask the user |
| CapCut crashed / closed | | Ask the user to reopen; re-run C0; check that the project reopened with your work; record what was lost |

After any failure that you then fix: `record_operation_recovery(..., recovered=true, evidence=..., evidence_files=[...])`. Recovery needs evidence too.
If the same step fails three times, stop and report what you saw instead of improvising.

## 5. Editorial guidance (taste, **[UNVERIFIED]**, not CapCut behaviour)

- Short-form 9:16: start on motion within the first 0–2.5 s, vary the shot every 1.8–3.5 s, keep text out of the bottom ~25%, right ~20% and top ~15% (platform UI overlap).
- Cinematic 16:9: mostly hard cuts, short dissolves (0.5–1.0 s) only where they help, consistent colour treatment across clips.
- Cut on musical beats where the music has a clear pulse; you can only judge this from waveform peaks, so say that is what you used.

## 6. Final report

State: what was exported and where; what `verify_export` returned; which operations are `verified` and which are only `executed_unverified`;
which steps relied on **[UNVERIFIED]** knowledge; what you could not judge (audio quality, motion); licences and authors of the media used.
