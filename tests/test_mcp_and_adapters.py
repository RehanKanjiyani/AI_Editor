'''MCP servers (driven by the OFFICIAL mcp client), config generation, and desktop-control logic.

Honest scope: the desktop-control tests run against tests/fake_desktop_server.py, a simulation. They verify our
diagnostic logic; they do NOT show that the real Windows backend works. The "spaces in path" test runs on the
current OS; it is a proxy for Windows paths, not a Windows run.
'''
import json, shutil, sys, types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapters import desktop_control, diagnose, setup_agents
from adapters.desktop_control import BACKENDS, capability_report, launch_command, run_live_check
from adapters.mcp_probe import full_env, probe_stdio_mcp
from adapters.diagnose import EXPECTED_TOOLS

FAKE = str(Path(__file__).resolve().parent / "fake_desktop_server.py")
SERVERS = {"media-tools": "media_tools_server.py", "workflow-tools": "workflow_tools_server.py",
           "analysis-tools": "analysis_tools_server.py"}


def _tool(res, name):
    return next(t for t in res["tools"] if t["name"] == name)


# ------------------------------------------------------------ MCP servers
@pytest.mark.parametrize("backend", ["auto", "fallback"])
@pytest.mark.parametrize("server", sorted(SERVERS))
def test_server_handshake_and_exact_tool_set(server, backend, tmp_path):
    res = probe_stdio_mcp([sys.executable, str(ROOT / "mcp_servers" / SERVERS[server])],
                          env=full_env(AIVE_WORKSPACE_DIR=str(tmp_path), AIVE_MCP_BACKEND=backend), timeout=60)
    assert res["ok"], res["error"]
    assert res["server_info"]["name"] == server
    assert {t["name"] for t in res["tools"]} == EXPECTED_TOOLS[server]
    assert all(t["description"] for t in res["tools"]), "every tool needs a description for the agent"


@pytest.mark.parametrize("backend", ["auto", "fallback"])
def test_tool_schemas_are_typed_not_all_strings(backend, tmp_path):
    '''The original fallback declared every parameter as a string; clients would send/validate wrongly.'''
    res = probe_stdio_mcp([sys.executable, str(ROOT / "mcp_servers" / "media_tools_server.py")],
                          env=full_env(AIVE_WORKSPACE_DIR=str(tmp_path), AIVE_MCP_BACKEND=backend), timeout=60)
    props = _tool(res, "search_videos")["input_schema"]["properties"]
    assert props["limit"]["type"] == "integer"
    assert props["use_cache"]["type"] == "boolean"
    assert props["min_duration"].get("type") == "number" or any(a.get("type") == "number" for a in props["min_duration"].get("anyOf", []))
    assert "query" in _tool(res, "search_videos")["input_schema"]["required"]


@pytest.mark.parametrize("backend", ["auto", "fallback"])
def test_workflow_tool_calls_end_to_end(backend, tmp_path):
    calls = [
        ("environment_status", {}),
        ("init_edit_project", {"project_name": "Demo", "brief": "test", "target_fps": 24}),
        ("capture_screen", {"project_id": "demo", "label": "x", "region": [0, 0, 1, 1]}),
        ("get_project_state", {"project_id": "../../etc"}),
        ("get_project_state", {"project_id": "nope"}),
        ("record_edit_operation", {"project_id": "demo", "action": "a", "description": "d", "status": "verified", "evidence": "e"}),
        ("record_edit_operation", {"project_id": "demo", "action": "a", "description": "d", "status": "bogus"}),
        ("init_edit_project", {"project_name": "Bad", "brief": "x", "target_fps": "abc"}),
        ("verify_ui_change", {"before_screenshot_path": "missing1.png", "after_screenshot_path": "missing2.png"}),
    ]
    res = probe_stdio_mcp([sys.executable, str(ROOT / "mcp_servers" / "workflow_tools_server.py")],
                          env=full_env(AIVE_WORKSPACE_DIR=str(tmp_path), AIVE_MCP_BACKEND=backend), calls=calls, timeout=90)
    assert res["ok"], res["error"]
    c = res["calls"]
    assert c[0]["structured"]["ok"] and c[0]["structured"]["mcp_backend"] == ("fallback" if backend == "fallback" else c[0]["structured"]["mcp_backend"])
    assert c[1]["structured"]["project"]["target_fps"] == 24
    # headless CI has no display: capture must FAIL CLEANLY with a useful message, never crash the server
    assert c[2]["structured"]["ok"] is False or c[2]["structured"]["appears_blank"] in (True, False)
    assert "Invalid project_id" in c[3]["text"]
    assert "not found" in c[4]["text"]
    assert "evidence file" in c[5]["text"]
    assert c[6]["structured"]["ok"] is False or c[6]["is_error"]  # invalid enum value
    assert c[7]["is_error"], "wrong argument type must be reported as an error"
    assert "Missing screenshot" in c[8]["text"]


def test_server_works_from_path_with_spaces_and_symbols(tmp_path):
    '''Launch from a directory like "C:\\Users\\Jane Doe\\My Videos & Stuff (1)" (here: same shape on this OS).'''
    weird = tmp_path / "My Videos & Stuff (1)"
    for d in ("core", "mcp_servers"):
        shutil.copytree(ROOT / d, weird / d, ignore=shutil.ignore_patterns("__pycache__"))
    other_cwd = tmp_path / "elsewhere"
    other_cwd.mkdir()
    ws = tmp_path / "work space"
    res = probe_stdio_mcp([sys.executable, str(weird / "mcp_servers" / "workflow_tools_server.py")], cwd=other_cwd,
                          env=full_env(AIVE_WORKSPACE_DIR=str(ws)), timeout=60,
                          calls=[("init_edit_project", {"project_name": "Space Test", "brief": "b"})])
    assert res["ok"], res["error"]
    assert res["calls"][0]["structured"]["ok"]
    assert (ws / "projects" / "space_test" / "project_state.json").is_file()


def test_probe_reports_bad_commands_without_raising():
    r = probe_stdio_mcp(["definitely-not-a-real-command-xyz"], timeout=10)
    assert r["ok"] is False and r["error"]
    r2 = probe_stdio_mcp([sys.executable, "-c", "import time; time.sleep(60)"], timeout=3)
    assert r2["ok"] is False


# ------------------------------------------------------- config generation
PY = r"C:\Program Files\Python 3.12\python.exe"
CU = [PY, "-m", "opencode_computer_use"]


def test_claude_config_format_is_separate_from_opencode():
    cfg = setup_agents.build_claude_config(PY, CU, platform="win32")
    assert set(cfg) == {"mcpServers"}
    assert set(cfg["mcpServers"]) == {"media-tools", "workflow-tools", "analysis-tools", "computer-use"}
    for s in cfg["mcpServers"].values():
        assert s["type"] == "stdio" and isinstance(s["command"], str) and isinstance(s["args"], list)
        assert "enabled" not in s and "environment" not in s
    assert cfg["mcpServers"]["media-tools"]["command"] == PY  # path with a space stays ONE argv element
    assert cfg["mcpServers"]["computer-use"]["args"] == ["-m", "opencode_computer_use"]


def test_opencode_v2_uses_mcp_servers_and_valid_fields():
    cfg = setup_agents.build_opencode_config(PY, CU, "v2")
    assert cfg["$schema"] == "https://opencode.ai/config.json"
    assert set(cfg["mcp"]) == {"servers"}, "V2 must not place server names directly under mcp"
    allowed = {"type", "command", "cwd", "environment", "disabled", "codemode", "timeout", "protocol", "pool"}
    for name, s in cfg["mcp"]["servers"].items():
        assert s["type"] == "local" and isinstance(s["command"], list) and s["command"][0]
        assert set(s) <= allowed, f"{name} has fields not in the V2 schema: {set(s) - allowed}"
        assert "enabled" not in s and s["codemode"] is False
    assert "mcpServers" not in cfg


def test_opencode_v1_legacy_format_still_available():
    cfg = setup_agents.build_opencode_config(PY, CU, "v1")
    assert "servers" not in cfg["mcp"] and cfg["mcp"]["media-tools"]["enabled"] is True
    with pytest.raises(ValueError):
        setup_agents.build_opencode_config(PY, CU, "v3")


def test_windows_npx_is_wrapped_in_cmd():
    cfg = setup_agents.build_claude_config(PY, [r"C:\Program Files\nodejs\npx.cmd", "-y", "open-computer-use@1.1.7", "mcp"], platform="win32")
    cu = cfg["mcpServers"]["computer-use"]
    assert cu["command"] == "cmd" and cu["args"][:2] == ["/c", r"C:\Program Files\nodejs\npx.cmd"]
    posix = setup_agents.build_claude_config("/usr/bin/python3", ["npx", "-y", "x"], platform="linux")
    assert posix["mcpServers"]["computer-use"]["command"] == "npx"


def test_setup_main_writes_files_and_links_skill_once(tmp_path, monkeypatch, capsys):
    (tmp_path / "skills" / "capcut-editor").mkdir(parents=True)
    (tmp_path / "skills" / "capcut-editor" / "SKILL.md").write_text("---\nname: capcut-editor\n---\n", encoding="utf-8")
    monkeypatch.setattr(setup_agents, "ROOT", tmp_path)
    assert setup_agents.main(["--target", "both", "--python", "/x/python", "--computer-use-cmd", "/x/python", "-m", "m"]) == 0
    claude = json.loads((tmp_path / ".mcp.json").read_text(encoding="utf-8"))
    oc = json.loads((tmp_path / "opencode.json").read_text(encoding="utf-8"))
    assert "mcpServers" in claude and "servers" in oc["mcp"]
    assert (tmp_path / ".claude" / "skills" / "capcut-editor" / "SKILL.md").is_file()
    assert not (tmp_path / ".opencode").exists(), "OpenCode reads .claude/skills; a second copy would register the skill twice"
    assert setup_agents.main(["--target", "opencode", "--python", "/x/python", "--opencode-schema", "v1", "--computer-use-cmd", "/x/python", "-m", "m"]) == 0
    assert (tmp_path / ".opencode" / "skills" / "capcut-editor" / "SKILL.md").is_file()
    assert "servers" not in json.loads((tmp_path / "opencode.json").read_text(encoding="utf-8"))["mcp"]


def test_setup_dry_run_writes_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(setup_agents, "ROOT", tmp_path)
    assert setup_agents.main(["--target", "claude", "--dry-run", "--computer-use-cmd", "py", "-m", "m"]) == 0
    assert "mcpServers" in capsys.readouterr().out and not list(tmp_path.iterdir())


# -------------------------------------------------------- desktop control
def test_rwarx_capability_map_is_complete():
    names = [t for ts in BACKENDS["rwarx"]["tools"].values() for t in ts]
    rep = capability_report("rwarx", names)
    assert rep["meets_requirements"] and not rep["missing_required"]


def test_open_computer_use_does_not_meet_requirements():
    '''Tool list from probing v1.1.7: no wait / active-window / focus tools, which is why it is not the default.'''
    tools = ["click", "drag", "get_app_state", "list_apps", "perform_secondary_action", "press_key", "scroll", "set_value", "type_text"]
    rep = capability_report("open-computer-use", tools)
    assert set(rep["missing_required"]) == {
        "active_window", "focus_window", "wait", "double_click", "mouse_move", "mouse_position",
        "mouse_down", "mouse_up", "list_monitors", "maximize_window"}
    assert rep["other_tools"] == ["perform_secondary_action", "set_value"]


def test_launch_command_and_unknown_backend():
    assert launch_command("rwarx", "/v/python") == ["/v/python", "-m", "opencode_computer_use"]
    assert launch_command("open-computer-use")[1:] == ["-y", "open-computer-use@1.1.7", "mcp"]
    with pytest.raises(KeyError):
        launch_command("nope")
    assert "@846ecfe697f5f1c132019ecc9fcd34a8f4e2f54f" in BACKENDS["rwarx"]["pip_spec"], "dependency must be pinned to a reviewed commit"


def _live(mode, **kw):
    return run_live_check("rwarx", [sys.executable, FAKE], env=full_env(FAKE_DESKTOP_MODE=mode), timeout=90, **kw)


def _status(res):
    return {c["name"]: c["status"] for c in res["checks"]}


def test_live_check_passes_only_when_everything_passes():
    res = _live("ok", force=True)
    assert res["desktop_control_verified"] is True, res["checks"]
    assert set(_status(res).values()) == {"PASS"}


@pytest.mark.parametrize("mode,failing", [("no_capcut", "window_list"), ("blank", "screenshot"), ("error_text", "screenshot")])
def test_live_check_detects_each_failure(mode, failing):
    res = _live(mode, force=True)
    assert res["desktop_control_verified"] is False
    assert _status(res)[failing] == "FAIL"


def test_error_text_convention_is_not_mistaken_for_success():
    '''rwarx returns failures as normal text ("ERROR (tool): ..."), so isError alone would miss them.'''
    assert desktop_control.is_error_text("rwarx", "ERROR (computer_screenshot): boom")
    assert not desktop_control.is_error_text("rwarx", "Active window: CapCut")


def test_live_check_skips_instead_of_faking_on_unsupported_platform(monkeypatch):
    stub = types.SimpleNamespace(platform="linux", executable=sys.executable)
    monkeypatch.setattr(desktop_control, "sys", stub)
    res = _live("ok")
    st = _status(res)
    assert st["screenshot"] == "SKIP" and st["focus_window"] == "SKIP"
    assert res["desktop_control_verified"] is False


def test_live_check_reports_unlaunchable_backend():
    res = run_live_check("rwarx", ["definitely-not-a-real-command-xyz"], force=True, timeout=10)
    assert res["checks"][0]["status"] == "FAIL" and res["desktop_control_verified"] is False


# ---------------------------------------------------------------- diagnose
def test_diagnose_end_to_end_against_fake(capsys, monkeypatch):
    monkeypatch.setenv("FAKE_DESKTOP_MODE", "ok")
    code = diagnose.main(["--json", "--force-live", "--computer-use-cmd", sys.executable, FAKE])
    out = json.loads(capsys.readouterr().out)
    rows = {c["name"]: c for c in out["checks"]}
    assert rows["server:media-tools"]["status"] == "PASS" and rows["server:workflow-tools"]["status"] == "PASS"
    assert rows["desktop:screenshot"]["status"] == "PASS"
    assert out["desktop_control_verified"] is True
    assert rows["capture_screen"]["status"] in ("SKIP", "PASS", "FAIL")
    assert code in (0, 1)


def test_diagnose_never_claims_verified_when_desktop_missing(capsys):
    # --force-live makes the live attempt happen on any platform, so a missing server is a real FAIL.
    diagnose.main(["--force-live", "--computer-use-cmd", "definitely-not-a-real-command-xyz"])
    text = capsys.readouterr().out
    assert "Desktop control: NOT VERIFIED" in text and "[FAIL] desktop:handshake" in text


def test_diagnose_skips_not_fails_on_unsupported_platform(capsys, monkeypatch):
    import adapters.desktop_control as dc
    monkeypatch.setattr(dc.sys, "platform", "linux")
    diagnose.main(["--computer-use-cmd", "definitely-not-a-real-command-xyz"])
    text = capsys.readouterr().out
    assert "[SKIP] desktop:handshake" in text and "[FAIL] desktop:handshake" not in text
    assert "Desktop control: NOT VERIFIED" in text
