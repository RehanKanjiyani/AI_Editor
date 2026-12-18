'''Core tests: providers, media manager, verification, capture, workflow.

Deterministic and offline: HTTP is faked; media fixtures are the committed, genuine files in tests/fixtures.
Tests that need ffprobe/ffmpeg are SKIPPED with an explicit reason when those tools are absent; no assertion
is weakened to make them pass without the tool.
'''
import dataclasses, os, shutil, sqlite3, struct, sys, time, wave
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.capture import CaptureError, capture_to_file
from core.config import AppConfig, _parse_dotenv
from core.errors import (InvalidIdentifierError, MediaDownloadError, ProviderAuthError, ProviderError,
                         ProviderRateLimitError, WorkflowStateError)
from core.media_manager import MediaManager
from core.media_providers import FreesoundProvider, JamendoProvider, MediaProvider, PexelsVideoProvider, PixabayVideoProvider
from core.models import MediaAsset, MediaType, OperationStatus, WorkflowStage
from core.verification import (compare_ui_screenshots, decode_check, validate_media_file, verify_export_video,
                               wait_until_stable)
from core.workflow import STAGE_ORDER, WorkflowManager

FIX = Path(__file__).resolve().parent / "fixtures"
TINY_AV = FIX / "tiny_av.mp4"
TINY_VO = FIX / "tiny_video_only.mp4"
FFPROBE = shutil.which("ffprobe")
FFMPEG = shutil.which("ffmpeg")

needs_ffprobe = pytest.mark.skipif(FFPROBE is None, reason="ffprobe not installed: cannot parse real MP4 structure")
needs_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not installed: cannot run full decode check")


def _resp(code=200, data=None, text="", ct="application/json"):
    r = MagicMock(status_code=code, headers={"Content-Type": ct}, text=text)
    r.json.return_value = data if data is not None else {}
    return r


class _Stream:
    '''Stand-in for a streaming requests response.'''
    def __init__(self, chunks, code=200):
        self.chunks = [chunks] if isinstance(chunks, bytes) else list(chunks)
        self.status_code = code
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def iter_content(self, chunk_size=65536):
        yield from self.chunks


def _cfg(tmp_path, **over):
    cfg = AppConfig.from_env(tmp_path, tmp_path / "ws", load_dotenv_file=False)
    cfg = dataclasses.replace(cfg, ffprobe_path=FFPROBE, ffmpeg_path=FFMPEG)
    return dataclasses.replace(cfg, **over) if over else cfg


def _asset(pid="1", provider="pexels", url="https://cdn.example/1.mp4", mtype=MediaType.VIDEO):
    return MediaAsset(provider=provider, provider_id=pid, media_type=mtype, title="Clip", source_url="https://x/1", download_url=url)


# ------------------------------------------------------------------ config
def test_dotenv_inline_comments_and_quotes(tmp_path):
    f = tmp_path / ".env"
    f.write_text("A=1  # c\nB='x # y'\n# skip\nC=\n", encoding="utf-8")
    assert _parse_dotenv(f) == {"A": "1", "B": "x # y", "C": ""}


def test_config_env_overrides(tmp_path, monkeypatch):
    monkeypatch.setenv("AIVE_MAX_DOWNLOAD_MB", "5")
    monkeypatch.setenv("AIVE_HTTP_TIMEOUT_SECONDS", "not-a-number")
    cfg = AppConfig.from_env(tmp_path, tmp_path / "ws", load_dotenv_file=False)
    assert cfg.max_download_mb == 5 and cfg.http_timeout_seconds == 30


# --------------------------------------------------------------- providers
def test_providers_parse_and_errors():
    s = MagicMock()
    s.get.return_value = _resp(200, {"videos": [{"id": 10, "duration": 9, "url": "https://pexels.com/video/city-10/", "user": {"name": "A"},
        "video_files": [{"quality": "hd", "file_type": "video/mp4", "width": 1080, "height": 1920, "link": "https://cdn/10.mp4"}]}]})
    assert PexelsVideoProvider("k", session=s).search("city")[0].canonical_key == "pexels:10"
    with pytest.raises(ProviderAuthError):
        PexelsVideoProvider(None).search("city")
    s.get.return_value = _resp(429, text="Cloudflare Just a moment", ct="text/html")
    with pytest.raises(ProviderRateLimitError):
        PixabayVideoProvider("k", session=s).search("city")
    s.get.return_value = _resp(200, {"results": [{"id": 7, "name": "Whoosh", "duration": 1.2, "previews": {"preview-hq-mp3": "https://fs/7.mp3"}}]})
    assert FreesoundProvider("k", session=s).search("whoosh")[0].file_extension == ".mp3"
    s.get.return_value = _resp(200, {"results": [
        {"id": "1", "name": "No", "audiodownload_allowed": False, "audiodownload": "https://j/1.mp3"},
        {"id": "2", "name": "Yes", "audiodownload_allowed": True, "audiodownload": "https://j/2.mp3"}]})
    assert [t.provider_id for t in JamendoProvider("k", session=s).search("beat")] == ["2"]


def test_api_key_never_leaks_into_errors():
    s = MagicMock()
    s.get.side_effect = requests.ConnectionError("HTTPSConnectionPool: /api/videos/?key=SECRET123&q=city failed")
    with pytest.raises(ProviderError) as ei:
        PixabayVideoProvider("SECRET123", session=s).search("city")
    assert "SECRET123" not in str(ei.value) and "***" in str(ei.value)
    s.get.side_effect = None
    s.get.return_value = _resp(500, text="bad request for client_id=TOPSECRET")
    with pytest.raises(ProviderError) as ei2:
        JamendoProvider("TOPSECRET", session=s).search("beat")
    assert "TOPSECRET" not in str(ei2.value)


# ----------------------------------------------------------- media manager
def test_download_dedup_with_real_mp4(tmp_path):
    payload = TINY_AV.read_bytes()
    sess = MagicMock()
    sess.get.side_effect = lambda *a, **k: _Stream(payload)
    mgr = MediaManager(_cfg(tmp_path), providers={}, session=sess)
    r1 = mgr.download_asset(_asset("1"), "p1")
    r2 = mgr.download_asset(_asset("1"), "p1")
    r3 = mgr.download_asset(_asset("2", "pixabay"), "p1")
    assert (r1["status"], r2["status"], r3["status"]) == ("downloaded", "deduplicated_by_key", "deduplicated_by_sha256")
    assert sess.get.call_count == 2
    assert Path(r1["record"]["local_path"]).read_bytes() == payload
    assert mgr.list_project_assets("p1")["count"] == 2
    assert not list((tmp_path / "ws" / "projects" / "p1" / "assets" / "footage").glob("*.part"))


def test_download_rejects_html_error_page(tmp_path):
    sess = MagicMock()
    sess.get.side_effect = lambda *a, **k: _Stream(b"<html>403 Forbidden</html>" * 20)
    with pytest.raises(MediaDownloadError):
        MediaManager(_cfg(tmp_path), providers={}, session=sess).download_asset(_asset("bad"), "p1")


@needs_ffprobe
def test_download_rejects_fabricated_and_truncated_mp4(tmp_path):
    '''Regression for the original failures: arbitrary bytes starting with an MP4 signature are NOT video.'''
    fake = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 512
    truncated = TINY_AV.read_bytes()[:2000]
    for i, payload in enumerate((fake, truncated)):
        sess = MagicMock()
        sess.get.side_effect = lambda *a, _p=payload, **k: _Stream(_p)
        mgr = MediaManager(_cfg(tmp_path), providers={}, session=sess)
        with pytest.raises(MediaDownloadError, match="ffprobe"):
            mgr.download_asset(_asset(f"f{i}"), "p1")
        assert not list((tmp_path / "ws").rglob("*.part"))


def test_download_size_cap_and_scheme_and_project_id(tmp_path):
    sess = MagicMock()
    sess.get.side_effect = lambda *a, **k: _Stream([b"\x00" * (1024 * 1024)] * 3)
    mgr = MediaManager(_cfg(tmp_path, max_download_mb=1), providers={}, session=sess)
    with pytest.raises(MediaDownloadError, match="exceeds"):
        mgr.download_asset(_asset("big"), "p1")
    assert not list((tmp_path / "ws").rglob("*.part"))
    with pytest.raises(MediaDownloadError, match="scheme"):
        mgr.download_asset(_asset("f", url="file:///etc/passwd"), "p1")
    for bad in ("../escape", "a/b", "..", "C:\\x", ""):
        with pytest.raises(InvalidIdentifierError):
            mgr.download_asset(_asset("x"), bad)
        with pytest.raises(InvalidIdentifierError):
            mgr.list_project_assets(bad)


def test_download_by_id_ignores_caller_supplied_url(tmp_path):
    class Fake(MediaProvider):
        name, supported_types = "fakeprov", (MediaType.VIDEO,)
        def search(self, *a, **k): return []
        def get_asset(self, pid, media_type=None): return _asset(pid, "fakeprov", url="https://authoritative.example/real.mp4")
    sess = MagicMock()
    sess.get.side_effect = lambda url, **k: _Stream(TINY_AV.read_bytes())
    mgr = MediaManager(_cfg(tmp_path), providers={"fakeprov": Fake("k")}, session=sess)
    res = mgr.download_by_id("p1", "fakeprov", "9", MediaType.VIDEO)
    assert res["resolved_from"] == "provider_api"
    assert sess.get.call_args.args[0] == "https://authoritative.example/real.mp4"
    with pytest.raises(Exception, match="does not offer"):
        mgr.download_by_id("p1", "fakeprov", "9", MediaType.MUSIC)


def test_sqlite_connections_are_closed(tmp_path, monkeypatch):
    '''An unclosed connection keeps the DB file locked on Windows.'''
    opened, closed = [], []
    real = sqlite3.connect
    class Tracked:
        def __init__(self, c): self._c = c
        def __getattr__(self, n): return getattr(self._c, n)
        def __setattr__(self, n, v):
            if n == "_c": object.__setattr__(self, n, v)
            else: setattr(self._c, n, v)  # e.g. row_factory must reach the real connection
        def close(self): closed.append(1); self._c.close()
    def tracking_connect(*a, **k):
        opened.append(1); return Tracked(real(*a, **k))
    monkeypatch.setattr("core.media_manager.sqlite3.connect", tracking_connect)
    mgr = MediaManager(_cfg(tmp_path), providers={}, session=MagicMock())
    mgr.cache.set_search("k", "pexels", {"items": []})
    assert mgr.cache.get_search("k", 60) == {"items": []}
    assert mgr.cache.by_key("none") is None and mgr.cache.by_sha("none") is None
    assert len(opened) == len(closed) and len(opened) >= 4


# -------------------------------------------------------------- verification
def test_wav_and_html_validation(tmp_path):
    w = tmp_path / "tone.wav"
    with wave.open(str(w), "wb") as wf:
        wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(8000)
        wf.writeframes(struct.pack("<4000h", *([0] * 4000)))
    r = validate_media_file(w)
    assert r.valid and r.duration_seconds == 0.5
    h = tmp_path / "err.mp4"
    h.write_bytes(b"<!DOCTYPE html><html>nope</html>" * 10)
    assert not validate_media_file(h).valid
    assert not validate_media_file(tmp_path / "missing.mp4").exists


def test_without_ffprobe_header_only_is_flagged(tmp_path):
    r = validate_media_file(TINY_AV, ffprobe_path=None)
    assert r.valid and not r.used_ffprobe and any("ffprobe not available" in w for w in r.warnings)


@needs_ffprobe
def test_real_mp4_parsed_by_ffprobe():
    r = validate_media_file(TINY_AV, FFPROBE)
    assert r.valid and r.used_ffprobe and r.has_video and r.has_audio
    assert (r.width, r.height) == (72, 128) and r.video_codec == "h264"
    assert r.duration_seconds == pytest.approx(1.0, abs=0.1)
    assert not validate_media_file(TINY_VO, FFPROBE).has_audio


@needs_ffprobe
def test_truncated_mp4_rejected(tmp_path):
    t = tmp_path / "cut.mp4"
    t.write_bytes(TINY_AV.read_bytes()[:2000])
    r = validate_media_file(t, FFPROBE)
    assert not r.valid and any("ffprobe failed" in e for e in r.errors)


def test_export_requires_ffprobe(tmp_path):
    r = verify_export_video(TINY_AV, ffprobe_path=None, stable_seconds=0)
    assert not r.valid and any("ffprobe is required" in e for e in r.errors)


@needs_ffprobe
def test_export_constraints_enforced():
    ok = verify_export_video(TINY_AV, FFPROBE, 0.5, 2.0, True, 72, 128, ffmpeg_path=FFMPEG, stable_seconds=0)
    assert ok.valid, ok.errors
    assert not verify_export_video(TINY_VO, FFPROBE, require_audio=True, stable_seconds=0).valid
    assert any("Width" in e for e in verify_export_video(TINY_AV, FFPROBE, expected_width=1080, stable_seconds=0).errors)
    assert any("< 5" in e for e in verify_export_video(TINY_AV, FFPROBE, min_duration_seconds=5, stable_seconds=0).errors)
    assert any("> 0.1" in e for e in verify_export_video(TINY_AV, FFPROBE, max_duration_seconds=0.1, stable_seconds=0).errors)


@needs_ffmpeg
def test_decode_check_detects_corruption(tmp_path):
    assert decode_check(TINY_AV, FFMPEG) == (True, "")
    data = bytearray(TINY_AV.read_bytes())
    for i in range(len(data) // 2, len(data) // 2 + 600):  # damage the middle (sample data)
        data[i] = 0xFF
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(bytes(data))
    ok, msg = decode_check(bad, FFMPEG)
    assert not ok and msg


def test_wait_until_stable(tmp_path):
    f = tmp_path / "a.bin"
    f.write_bytes(b"x" * 10)
    assert wait_until_stable(f, stable_seconds=0.3, interval=0.05, timeout=5)
    assert not wait_until_stable(tmp_path / "nope", stable_seconds=0.3, interval=0.05, timeout=0.5)
    f2 = tmp_path / "grow.bin"
    f2.write_bytes(b"x")
    import threading
    stop = threading.Event()
    def grow():
        while not stop.is_set():
            with f2.open("ab") as fh: fh.write(b"x")
            time.sleep(0.02)
    th = threading.Thread(target=grow); th.start()
    try:
        assert not wait_until_stable(f2, stable_seconds=0.5, interval=0.05, timeout=1.0)
    finally:
        stop.set(); th.join()


def test_ui_diff(tmp_path):
    a = Image.new("RGB", (100, 100), (10, 10, 10)); a.save(tmp_path / "a.png")
    b = a.copy(); b.paste((250, 50, 50), (10, 10, 60, 60)); b.save(tmp_path / "b.png")
    Image.new("RGB", (50, 50)).save(tmp_path / "small.png")
    assert not compare_ui_screenshots(tmp_path / "a.png", tmp_path / "a.png")["changed"]
    d = compare_ui_screenshots(tmp_path / "a.png", tmp_path / "b.png")
    assert d["changed"] and d["diff_bounding_box"] == [10, 10, 60, 60]
    assert compare_ui_screenshots(tmp_path / "a.png", tmp_path / "b.png", region=[70, 70, 100, 100])["changed"] is False
    sz = compare_ui_screenshots(tmp_path / "a.png", tmp_path / "small.png")
    assert sz["comparable"] is False and sz["changed"] is False
    with pytest.raises(ValueError):
        compare_ui_screenshots(tmp_path / "a.png", tmp_path / "b.png", region=[0, 0, 500, 500])
    with pytest.raises(FileNotFoundError):
        compare_ui_screenshots(tmp_path / "a.png", tmp_path / "missing.png")


# ------------------------------------------------------------------ capture
def test_capture_to_file(tmp_path):
    noisy = Image.effect_noise((64, 48), 80)
    info = capture_to_file(tmp_path, "My Label!!", grab=lambda *a: noisy)
    assert Path(info["path"]).name == "0001_my_label.png" and not info["appears_blank"]
    black = capture_to_file(tmp_path, "x", grab=lambda *a: Image.new("RGB", (10, 10)))
    assert black["appears_blank"] and Path(black["path"]).name == "0002_x.png"
    with pytest.raises(CaptureError):
        capture_to_file(tmp_path, "x", region=[5, 5, 5, 9], grab=lambda *a: noisy)


# ----------------------------------------------------------------- workflow
def _shot(wf, pid, label="s", noisy=True):
    return wf.capture_evidence(pid, label, grab=lambda *a: Image.effect_noise((40, 30), 60) if noisy else Image.new("RGB", (4, 4)))


def test_project_id_validation(tmp_path):
    wf = WorkflowManager(_cfg(tmp_path))
    st = wf.init_project("Demo Reel!", "15s vertical montage")
    assert st.project_id == "demo_reel"
    for bad in ("../x", "a/b", "A_B", "", "-x", "x" * 65):
        with pytest.raises(InvalidIdentifierError):
            wf.load_project(bad)
    with pytest.raises(WorkflowStateError):
        wf.init_project("Demo Reel", "again")
    with pytest.raises(WorkflowStateError):
        wf.init_project("???", "no usable name")


def test_stage_rules(tmp_path):
    wf = WorkflowManager(_cfg(tmp_path))
    pid = wf.init_project("p", "b").project_id
    with pytest.raises(WorkflowStateError):
        wf.advance_stage(pid, WorkflowStage.DESKTOP_EDIT)
    for stage in STAGE_ORDER[1:-1]:
        wf.advance_stage(pid, stage)
    with pytest.raises(WorkflowStateError, match="verify_export"):
        wf.advance_stage(pid, WorkflowStage.COMPLETED)


def test_evidence_gating(tmp_path):
    wf = WorkflowManager(_cfg(tmp_path))
    pid = wf.init_project("p", "b").project_id
    with pytest.raises(WorkflowStateError, match="description"):
        wf.record_operation(pid, "split", "cut", OperationStatus.VERIFIED)
    shot = _shot(wf, pid)
    with pytest.raises(WorkflowStateError, match="evidence file"):
        wf.record_operation(pid, "split", "cut", OperationStatus.VERIFIED, evidence="looks right")
    with pytest.raises(WorkflowStateError, match="not found"):
        wf.record_operation(pid, "split", "cut", OperationStatus.VERIFIED, evidence="e", evidence_files=["screenshots/ghost.png"])
    outside = tmp_path / "outside.png"
    Image.new("RGB", (4, 4), (1, 2, 3)).save(outside)
    with pytest.raises(WorkflowStateError, match="outside"):
        wf.record_operation(pid, "split", "cut", OperationStatus.VERIFIED, evidence="e", evidence_files=[str(outside)])
    pd = wf.project_dir(pid) / "screenshots"
    (pd / "empty.png").write_bytes(b"")
    (pd / "corrupt.png").write_bytes(b"not a png at all")
    for name, msg in (("empty.png", "empty"), ("corrupt.png", "readable image")):
        with pytest.raises(WorkflowStateError, match=msg):
            wf.record_operation(pid, "a", "d", OperationStatus.VERIFIED, evidence="e", evidence_files=[f"screenshots/{name}"])
    op = wf.record_operation(pid, "split", "cut at 2s", OperationStatus.VERIFIED, evidence="clip split visible at playhead",
                             evidence_files=[shot["relative_path"]])
    assert op.status == OperationStatus.VERIFIED and op.evidence_files == [shot["relative_path"]]


def test_verify_requires_fresh_evidence(tmp_path):
    wf = WorkflowManager(_cfg(tmp_path))
    pid = wf.init_project("p", "b").project_id
    old = _shot(wf, pid, "before")
    past = time.time() - 120
    os.utime(wf.project_dir(pid) / old["relative_path"], (past, past))
    op = wf.record_operation(pid, "import", "imported clips")
    assert op.status == OperationStatus.EXECUTED_UNVERIFIED
    with pytest.raises(WorkflowStateError, match="predates"):
        wf.verify_operation(pid, op.operation_id, "media panel shows clips", [old["relative_path"]])
    fresh = _shot(wf, pid, "after")
    done = wf.verify_operation(pid, op.operation_id, "media panel shows 3 thumbnails", [fresh["relative_path"]])
    assert done.status == OperationStatus.VERIFIED
    with pytest.raises(WorkflowStateError, match="not found"):
        wf.verify_operation(pid, "op_nope", "e", [fresh["relative_path"]])


def test_recovery_requires_evidence(tmp_path):
    wf = WorkflowManager(_cfg(tmp_path))
    pid = wf.init_project("p", "b").project_id
    op = wf.record_operation(pid, "drag", "drag clip")
    with pytest.raises(WorkflowStateError):
        wf.mark_recovery(pid, op.operation_id, "missed", "retry", True, evidence="fixed")
    failed = wf.mark_recovery(pid, op.operation_id, "missed", "will retry", False)
    assert failed.status == OperationStatus.FAILED
    shot = _shot(wf, pid)
    rec = wf.mark_recovery(pid, op.operation_id, "missed", "re-targeted", True, "clip now on track", [shot["relative_path"]])
    assert rec.status == OperationStatus.RECOVERED


def test_export_cannot_verify_without_ffprobe(tmp_path):
    wf = WorkflowManager(_cfg(tmp_path, ffprobe_path=None))
    pid = wf.init_project("p", "b", target_resolution="72x128").project_id
    exp = wf.project_dir(pid) / "exports" / "final.mp4"
    shutil.copy(TINY_AV, exp)
    res = wf.verify_project_export(pid, exp, stable_seconds=0)
    assert res["export_verified"] is False
    assert not wf.load_project(pid).export_verified


def _capcut_export(wf, pid, name="final.mp4", src=None):
    '''The honest export flow: record the export, export (simulated by a file copy), attach evidence.'''
    op = wf.begin_export_operation(pid, f"exports/{name}")
    exp = wf.project_dir(pid) / "exports" / name
    shutil.copy(src or TINY_AV, exp)
    time.sleep(0.01)
    wf.verify_operation(pid, op.operation_id, "export-complete dialog visible", [_shot(wf, pid)["relative_path"]])
    return op, exp


@needs_ffprobe
def test_full_workflow_to_completion_and_loop_back(tmp_path):
    wf = WorkflowManager(_cfg(tmp_path))
    pid = wf.init_project("Demo", "15s", target_resolution="72x128").project_id
    for stage in STAGE_ORDER[1:-1]:
        wf.advance_stage(pid, stage)
    op, exp = _capcut_export(wf, pid)
    res = wf.verify_project_export(pid, exp, 0.5, 2.0, True, stable_seconds=0, export_operation_id=op.operation_id)
    assert res["export_verified"], res["problems"]
    assert wf.advance_stage(pid, WorkflowStage.COMPLETED).current_stage == WorkflowStage.COMPLETED
    st = wf.advance_stage(pid, WorkflowStage.REFINE_CORRECTIONS)  # sent back to editing
    assert st.export_verified is False
    wf.advance_stage(pid, WorkflowStage.EXPORT_VERIFY)
    op2, wrong = _capcut_export(wf, pid, "wrong_size.mp4")
    bad = wf.verify_project_export(pid, wrong, 10, None, False, stable_seconds=0, export_operation_id=op2.operation_id)
    assert bad["export_verified"] is False  # 1s clip fails the 10s minimum
    with pytest.raises(WorkflowStateError):
        wf.advance_stage(pid, WorkflowStage.COMPLETED)


def test_workspace_audit(tmp_path):
    wf = WorkflowManager(_cfg(tmp_path))
    pid = wf.init_project("p", "b").project_id
    assert wf.audit_workspace(pid)["valid"]
    (wf.project_dir(pid) / "assets_manifest.json").write_text("{broken", encoding="utf-8")
    rep = wf.audit_workspace(pid)
    assert not rep["valid"] and any("unreadable" in i for i in rep["issues"])
