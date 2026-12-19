# MCP tools reference

Generated from the live servers (`tools/list`) by `python scripts/gen_tool_docs.py`, so it matches the code. Every tool returns a JSON object; failures return `ok: false` with `error_type`, `error` and, where possible, a hint, not an exception trace. `computer-use` tools belong to the third-party backend and are not listed (see `docs/SETUP_WINDOWS.md`).


## media-tools (7 tools)

### `list_media_providers`

List media providers and whether their API key is configured.

### `search_videos`

Search Pexels/Pixabay for real stock video footage. orientation: landscape|portrait|square.

| Parameter | Type | Required |
|---|---|---|
| `query` | string | yes |
| `limit` | integer | no |
| `orientation` | string | no |
| `min_duration` | number | no |
| `max_duration` | number | no |
| `providers` | array | no |
| `use_cache` | boolean | no |

### `search_audio`

Search Freesound (audio_kind=sfx) or Jamendo (audio_kind=music) for real audio assets.

| Parameter | Type | Required |
|---|---|---|
| `query` | string | yes |
| `audio_kind` | string | no |
| `limit` | integer | no |
| `min_duration` | number | no |
| `max_duration` | number | no |
| `providers` | array | no |
| `use_cache` | boolean | no |

### `get_asset_info`

Get authoritative metadata and download link for one asset from the provider's API.
media_type (video|music|sfx) matters for Freesound, which serves both music and SFX: it is preserved in the result.

| Parameter | Type | Required |
|---|---|---|
| `provider` | string | yes |
| `provider_id` | string | yes |
| `media_type` | string | no |

### `download_asset`

Download, deduplicate, organize and validate an asset found via search_videos/search_audio.

The asset is re-resolved from the provider's own API using provider + provider_id. The optional
title/source_url/download_url/file_extension/author/license_name arguments are accepted for
compatibility but IGNORED: download URLs typed by an agent are never trusted.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `provider` | string | yes |
| `provider_id` | string | yes |
| `media_type` | string | no |
| `filename_prefix` | string | no |
| `title` | string | no |
| `source_url` | string | no |
| `download_url` | string | no |
| `file_extension` | string | no |
| `author` | string | no |
| `license_name` | string | no |

### `list_workspace_assets`

List downloaded assets and metadata for a project.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |

### `verify_media_file`

Validate a local media file and report how much was verified: `verification_level` is none | header (signature+size only) |
structure (ffprobe parsed the container) | decoded (ffmpeg decoded everything). Only structure/decoded are `fully_verified`.

| Parameter | Type | Required |
|---|---|---|
| `file_path` | string | yes |


## workflow-tools (13 tools)

### `environment_status`

Report tool availability: MCP backend, ffprobe/ffmpeg, workspace, which optional API keys are set (never their values).

### `init_edit_project`

Initialize a new editing project workspace and state file.

require_edit_plan=true (default) enforces the editing-intelligence gates: an approved, valid edit plan (analysis-tools:
build_edit_plan / approve_edit_plan) before CapCut work starts, and a passing critique_export of the current export before
10_completed. Set false only for a manual project without analysis.

| Parameter | Type | Required |
|---|---|---|
| `project_name` | string | yes |
| `brief` | string | yes |
| `project_id` | string | no |
| `aspect_ratio` | string | no |
| `target_resolution` | string | no |
| `target_fps` | integer | no |
| `target_duration_seconds` | number | no |
| `reference_notes` | array | no |
| `require_edit_plan` | boolean | no |

### `list_edit_projects`

List all initialized projects.

### `get_project_state`

Get current project workflow stage and operations ledger.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |

### `advance_workflow_stage`

Advance one stage, or roll back to an earlier one for corrections.

Rolling back drops the completion records of that stage and later ones, marks later operations `invalidated`, and clears the
verified export and critique: re-export and re-verify. Gates (each has an explicit, recorded override):
leaving 3_collect_organize needs fully verified media (allow_partial_media) and, when require_edit_plan, an approved valid plan (allow_unplanned);
10_completed needs a verified export (an external one needs accept_external_export) and, when require_edit_plan, a passing critique
of that export (accept_unreviewed_edit). Overrides are listed in `accepted_risks`.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `next_stage` | string | yes |
| `capcut_project_name` | string | no |
| `allow_partial_media` | boolean | no |
| `accept_external_export` | boolean | no |
| `allow_unplanned` | boolean | no |
| `accept_unreviewed_edit` | boolean | no |

### `capture_screen`

Save a real screenshot of the desktop to <project>/screenshots/NNNN_<label>.png and return its path.

Use the returned `relative_path` as evidence_files for record/verify calls, and the `path` values with
verify_ui_change. region = [left, top, right, bottom] in virtual-desktop pixels. Check `appears_blank`:
a blank capture (locked screen / minimised RDP) is not evidence of anything.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `label` | string | yes |
| `region` | array | no |

### `record_edit_operation`

Log a CapCut desktop action. status=verified requires `evidence` text AND evidence_files (screenshots saved via capture_screen).
plan_item = the edit-plan item id (e.g. "c3") this action carries out, so progress against the plan is traceable.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `action` | string | yes |
| `description` | string | yes |
| `status` | string | no |
| `evidence` | string | no |
| `evidence_files` | array | no |
| `plan_item` | string | no |

### `verify_edit_operation`

Mark a logged action VERIFIED. evidence_files must exist inside the project and be newer than the logged action.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `operation_id` | string | yes |
| `evidence` | string | yes |
| `evidence_files` | array | yes |

### `record_operation_recovery`

Record a failed UI action and its recovery outcome. recovered=true requires evidence text and evidence_files.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `operation_id` | string | yes |
| `error` | string | yes |
| `recovery_action` | string | yes |
| `recovered` | boolean | yes |
| `evidence` | string | no |
| `evidence_files` | array | no |

### `verify_ui_change`

Compare two saved screenshots (same pixel size) to confirm an input changed the UI.

region = [left, top, right, bottom] limits the comparison (e.g. to the timeline). If project_id is given,
relative paths resolve inside that project. Returns comparable=false if the sizes differ.

| Parameter | Type | Required |
|---|---|---|
| `before_screenshot_path` | string | yes |
| `after_screenshot_path` | string | yes |
| `min_changed_ratio` | number | no |
| `region` | array | no |
| `project_id` | string | no |

### `begin_export_operation`

Record that a CapCut export is about to start (stage 9_export_verify). Call BEFORE clicking Export, then attach a screenshot of
the export-complete state with verify_edit_operation, then call verify_export with the returned operation_id.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `destination` | string | yes |
| `description` | string | no |

### `verify_export`

Verify an export's structure (ffprobe + full decode) AND its provenance. A valid video alone is not a CapCut export.

provenance="capcut" (default) needs export_operation_id from begin_export_operation, screenshot evidence on that operation, a file written after it,
and a file that is not a copy of a source asset. provenance="external" registers a file made elsewhere (external_note required); completing
then needs accept_external_export. Returns `problems` explaining anything that failed.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `export_path` | string | yes |
| `min_duration_seconds` | number | no |
| `max_duration_seconds` | number | no |
| `require_audio` | boolean | no |
| `export_operation_id` | string | no |
| `provenance` | string | no |
| `external_note` | string | no |

### `audit_project_workspace`

Audit project directories, state, and manifest integrity.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |


## analysis-tools (28 tools)

### `analysis_status`

What analysis can run here: ffmpeg/ffprobe, and which optional extras (local transcription, on-screen-text OCR) are installed.

### `analyze_reference_video`

Analyse a reference video into a structured style profile saved at analysis/reference_profile.json.

Measures shots and cut rate, pacing curve, transitions (cut/dissolve/fade), motion+audio energy, key moments, tempo and cut/beat alignment, aspect
and composition, and (with the OCR extra) on-screen text. `editing_targets` holds the numbers later stages use. CPU-only.
video_path may be absolute or relative to the project folder.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `video_path` | string | yes |
| `max_seconds` | number | no |
| `ocr_samples` | integer | no |

### `get_reference_profile`

Return the saved reference profile (summary by default; full=true for every shot, curve and keyframe metric).

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `full` | boolean | no |

### `index_footage`

Index clips: shots, thumbnails, exposure/sharpness/motion, black/static/blurry flags, duplicate shots, audio presence. Results are saved per
clip with its original path and hash (and provider metadata from the assets manifest). paths=None indexes every video under assets/footage.
Unknown durations and silent videos are handled and reported, not assumed.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `paths` | array | no |
| `max_seconds` | number | no |
| `force` | boolean | no |

### `get_footage_index`

Summary of all indexed clips, or the full record (shots, flags, annotations, transcript, manifest link) of one clip_id.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `clip_id` | string | no |

### `make_contact_sheet`

Write ONE PAGE of a contact sheet and return its image path plus paging data. Every indexed shot is covered across pages (nothing is dropped): shots are ordered by
clip then shot number, `per_page` tiles per page, each tile labelled with clip id, shot number, source-time range and inspection status. clip_id=None covers the whole
project. Response: page, total_pages, next_page (null on the last page), next_call, and `tiles` (clip_id, shot_index, start, end, source_path, status). Look at the image,
then annotate_footage (shot_index=...) for what you SEE, or mark_shots_inspected for shots that show nothing relevant. only_uninspected=true shows just usable shots still
needing inspection; that set shrinks as you work, so keep requesting page 1. Check get_annotation_coverage to know when everything has been looked at.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `clip_id` | string | no |
| `page` | integer | no |
| `per_page` | integer | no |
| `only_uninspected` | boolean | no |

### `annotate_footage`

Record what is actually visible in a time range of a clip (description required). Give start+end (seconds in the SOURCE clip) or a shot_index (range defaults to
that shot). The annotation is linked to the clip, its source file and the shots it overlaps. framing: good | ok | poor. An identical annotation is not added twice
(returns the existing one with duplicate=true); pass annotation_id to correct an existing annotation in place. This is the evidence the selector uses for relevance;
file names, titles and image metrics are NOT. Write only what you can see in the thumbnails or preview; never describe a shot you have not looked at.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `clip_id` | string | yes |
| `start` | number | no |
| `end` | number | no |
| `description` | string | no |
| `tags` | array | no |
| `subjects` | array | no |
| `actions` | array | no |
| `framing` | string | no |
| `quality_note` | string | no |
| `shot_index` | integer | no |
| `annotation_id` | string | no |

### `mark_shots_inspected`

Record that you LOOKED at these shots (contact sheet or preview) and they show nothing relevant, with a note saying what they show instead. This is different
from uninspected shots: it makes coverage complete without inventing a description. Use annotate_footage when the shot does show something. Shots that already have
annotations are skipped. Never mark shots you have not looked at.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `clip_id` | string | yes |
| `shot_indices` | array | yes |
| `note` | string | yes |

### `get_annotation_coverage`

Which shots have been inspected: per shot annotated | partially_annotated | inspected_nothing_relevant | uninspected (unusable shots are listed but need no inspection).
`complete` is true only when every usable shot is annotated or explicitly marked. `next_to_inspect` lists what to look at next (clip, shot, time range).

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `clip_id` | string | no |
| `limit` | integer | no |

### `import_transcript`

Attach a speech transcript to a clip: SRT text or segments [{start,end,text}] from any tool/model.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `clip_id` | string | yes |
| `srt_text` | string | no |
| `segments` | array | no |
| `backend` | string | no |

### `transcribe_clip`

Transcribe a clip locally on CPU with faster-whisper if it is installed (optional). Otherwise returns available=false; use import_transcript.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `clip_id` | string | yes |
| `model_size` | string | no |

### `search_footage`

Find moments by what annotations and transcripts say (never by file name). Returns source path + timestamps for each hit.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `query` | string | yes |
| `limit` | integer | no |

### `select_clips`

Choose moments for the edit. Each candidate shows score components (relevance, quality, action, composition, reference similarity, duration fit,
continuity), reasons, warnings, source path and in/out points. Duplicates, unusable and flagged shots are excluded with reasons. Unannotated footage cannot
satisfy a subject: warnings say which shots need annotation. Saved to analysis/selection.json.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `subject` | string | no |
| `target_duration` | number | no |
| `max_uses_per_clip` | integer | no |
| `avoid_clip_ids` | array | no |
| `require_relevance` | boolean | no |
| `use_reference` | boolean | no |

### `build_edit_plan`

Build the edit plan (analysis/edit_plan.json) from the saved selection, the reference style, and the project's brief/target: clip order, exact in/out,
timeline positions, transitions mix from the reference, crop to the target aspect, optional text items [{kind,text,start,end,position,...}].
Run select_clips first. Returns validation. Replaces a previous draft (history is kept).

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `text_items` | array | no |
| `snap_to_music_beats` | boolean | no |

### `get_edit_plan`

Return the current edit plan (clips with exact source in/out and timeline positions, audio, text, status, revision, history).

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |

### `validate_edit_plan`

Check the plan against the footage index and manifest: ranges inside sources, no gaps, files exist, unusable/duplicate shots, audio roles vs asset types,
speech vs music conflicts, text inside the video. errors block approval; warnings are advice.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |

### `revise_edit_plan`

Edit the plan with operations (all-or-none; bumps the revision, back to draft). Ops: set_trim{id,in_s?,out_s?}, set_speed{id,speed}, move_clip{id,position},
remove_clip{id}, insert_clip{position,id,source_path,in_s,out_s,...}, replace_clip{id_to_replace,id,source_path,in_s,out_s,...}, set_transition{id,transition{type,duration}},
set_crop{id,crop{...}}, set_mute{id,mute}, add_audio{audio{...}}, set_audio{id,changes}, remove_audio{id}, add_text{text{...}}, set_text{id,changes}, remove_text{id}, set_target{target{...}}.
Timeline positions are recomputed automatically.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `operations` | array | yes |
| `note` | string | no |

### `approve_edit_plan`

Approve the current revision (only if it validates). Needed before leaving 3_collect_organize when the project requires a plan.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |

### `get_capcut_steps`

Ordered CapCut steps for the plan, each with the observation that must be seen before it counts (then record_edit_operation with plan_item and
capture_screen evidence). since_revision=N returns only the steps for what changed since revision N.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `since_revision` | integer | no |

### `suggest_music`

Build music search queries from the brief + reference style and search the configured providers (Jamendo). Returns ranked candidates from provider metadata
only (a preview has not been measured yet): confirm with evaluate_audio_asset. If no provider key is set, returns the queries so you can search manually.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `limit` | integer | no |

### `evaluate_audio_asset`

Download the asset's provider preview (resolved by id from the provider API), measure it (tempo, onsets, loudness, clipping) and score it against the plan.
media_type=music: duration, tempo vs reference, cuts on beats (with a suggested start offset), mood, speech conflict, licence; use add_music_to_plan next.
media_type=sfx: REQUIRES slot_time (seconds on the edit timeline; slot_kind whoosh|hit|pop optional): scores sound character, duration, timing/attack alignment,
overlap with speech and music, repetition, licence, technical quality, and returns a suggested placement/trim/volume, blockers and attribution; use add_sfx_to_plan next.
Stored for the add_* tools. Nothing is added to the plan here.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `provider` | string | yes |
| `provider_id` | string | yes |
| `media_type` | string | no |
| `slot_time` | number | no |
| `slot_kind` | string | no |

### `add_music_to_plan`

Add an evaluated music track to the plan as role=music: start offset from the evaluation, fades, ducked under speech, attribution stored. Revises the plan.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `canonical_key` | string | yes |

### `suggest_sfx_slots`

Propose where sound effects could be placed (transitions, hard cuts, text appearing), skipping speech, with a search query for each. Then suggest_sfx (search + metadata ranking for one slot),
evaluate_audio_asset(media_type=sfx, slot_time=...), and add_sfx_to_plan. Slots are proposals only; nothing is added automatically.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |

### `suggest_sfx`

Search Freesound for effects for ONE placement slot (a time from suggest_sfx_slots, or any time in the edit; slot_kind whoosh|hit|pop) and rank them from provider
metadata only: character match, duration fit, licence, repetition and speech/music overlap at that time. Nothing is downloaded or added. Confirm a candidate with
evaluate_audio_asset(media_type=sfx, slot_time=...) and add it with add_sfx_to_plan. Results with `blockers` (speech overlap, non-commercial licence) are listed but not recommended.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `slot_time` | number | yes |
| `slot_kind` | string | no |
| `limit` | integer | no |

### `add_sfx_to_plan`

Insert an evaluated sound effect (from evaluate_audio_asset with media_type=sfx) into the plan as role=sfx at timeline_start (default: the evaluation's suggestion),
with the suggested trim and volume unless overridden. Rejects: an unevaluated or missing asset, a non-sfx asset, a time outside the edit, an invalid trim, and evaluations
with blockers unless allow_blocked=true AND override_reason after review (both are recorded on the plan item as `overrides`). The final interval is re-checked at insertion against dialogue, voiceover and every clip whose source audio is unmuted, so a custom timeline_start cannot place an effect over speech even if the evaluation was safe; blockers that do not depend on position (e.g. a non-commercial licence) always carry over. Creates a new draft plan revision; the plan needs re-approval.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `canonical_key` | string | yes |
| `timeline_start` | number | no |
| `in_s` | number | no |
| `out_s` | number | no |
| `volume_db` | number | no |
| `allow_blocked` | boolean | no |
| `override_reason` | string | no |

### `critique_export`

Inspect an exported (or draft-exported) video against the plan and record the result on the project. Checks duration/resolution/aspect, planned cut times,
unplanned cuts, content at each planned moment (perceptual match to the source), black frames/gaps, freezes, pacing, audio (missing, clipping, loudness, silence),
and text (OCR if installed). Each issue has a specific correction. UNVERIFIED items (e.g. music-vs-speech balance) are listed. A pass does not prove the edit is good.
export_path defaults to the verified export of the project; draft exports (e.g. a low-effort export before the final) work too.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `export_path` | string | no |

### `apply_critique_corrections`

Turn the mechanical corrections of the last critique into a new plan revision (draft) and return the CapCut steps for exactly what changed; issues without a
mechanical fix are returned as `manual`. Then perform the steps in CapCut (roll back to 8_refine_corrections first), re-export and run critique_export again.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |
| `issue_ids` | array | no |

### `get_critique`

Return the most recent saved critique for the project.

| Parameter | Type | Required |
|---|---|---|
| `project_id` | string | yes |

