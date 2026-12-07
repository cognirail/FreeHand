"""Worker isolation: bash commands run under a configured sandbox prefix, and a persistent MCP daemon started
outside that sandbox only serves the tools it was told to allow."""
from __future__ import annotations

import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest
from fakes import FakeResponses, call, make_session, say, transcript
from test_mcp import STDIO_SERVER

from freehand import mcp
from freehand.runtime import agent as runtime


def _run_one_bash(tmp_path: Path, command: str, **config) -> str:
    srv = FakeResponses([[call("bash", 1, command=command)], [say("done")]])
    try:
        h = make_session(tmp_path, srv.url, **config)
        assert runtime.Agent(h).run() == 0
    finally:
        srv.close()
    return next(i["output"] for i in transcript(h) if i.get("type") == "function_call_output")


def test_bash_runs_under_the_sandbox_prefix(tmp_path):
    out = _run_one_bash(tmp_path, 'echo "inside=$FH_SANDBOXED"', bash_sandbox=["env", "FH_SANDBOXED=yes"])
    assert out.startswith("inside=yes\n[exit 0")


def test_without_a_sandbox_bash_runs_directly(tmp_path):
    assert _run_one_bash(tmp_path, 'echo "inside=$FH_SANDBOXED"').startswith("inside=\n[exit 0")


@pytest.mark.parametrize("bad", [[], "srt", [""], ["srt", 1]])
def test_a_malformed_sandbox_setting_refuses_to_run_the_command(tmp_path, bad):
    marker = tmp_path / "ran"
    out = _run_one_bash(tmp_path, f"touch {marker}", bash_sandbox=bad)
    assert out.startswith("bash: bash_sandbox must be a non-empty list of strings")
    assert not marker.exists()


def test_an_explicit_socket_path_wins_over_the_derived_one():
    assert mcp._socket_path("files", {"command": "x", "socket": "/tmp/fh-w.sock"}) == Path("/tmp/fh-w.sock")


@pytest.fixture()
def allowed_daemon(tmp_path):
    if not hasattr(socket, "AF_UNIX"):
        pytest.skip("Unix sockets required")
    script = tmp_path / "fake_mcp.py"
    script.write_text(STDIO_SERVER)
    sock = Path(tempfile.mkdtemp(dir="/tmp")) / "w.sock"          # tmp_path is too long for a socket on macOS
    spec = {"command": sys.executable, "args": [str(script)], "socket": str(sock), "allowed_tools": ["echo"]}
    t = threading.Thread(target=mcp.serve_daemon, args=("files", spec), kwargs={"idle_s": 30}, daemon=True)
    t.start()
    deadline = time.time() + 10
    while not sock.exists() and time.time() < deadline:
        time.sleep(0.05)
    yield sock
    try:
        mcp._sock_call(sock, {"op": "stop"}, timeout=2.0)
    except (OSError, mcp.McpError):
        pass
    t.join(timeout=5)


def test_the_daemon_lists_and_calls_only_allowed_tools(allowed_daemon):
    names = [t["name"] for t in mcp._sock_call(allowed_daemon, {"op": "tools"}, timeout=10)["tools"]]
    assert names == ["echo"]
    with pytest.raises(mcp.McpError, match="'fail' of files is not allowed here; allowed: echo"):
        mcp._sock_call(allowed_daemon, {"op": "call", "tool": "fail", "arguments": {}}, timeout=10)
    result = mcp._sock_call(allowed_daemon, {"op": "call", "tool": "echo", "arguments": {"text": "hi"}}, timeout=10)
    assert result["result"]["content"][0]["text"].startswith("hi")


def test_the_daemon_takes_its_lifetime_and_tool_timeout_from_the_spec(tmp_path, monkeypatch):
    seen = {}

    class FakeClient:
        def __init__(self, name, spec, timeout=mcp.TIMEOUT_S):
            seen["timeout"] = timeout

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

    monkeypatch.setattr(mcp, "Client", FakeClient)
    sock = Path(tempfile.mkdtemp(dir="/tmp")) / "t.sock"
    t0 = time.time()
    spec = {"command": "unused", "socket": str(sock), "idle_s": 0.3, "timeout_s": 900}
    assert mcp.serve_daemon("slow", spec) == 0
    assert seen["timeout"] == 900.0 and time.time() - t0 < 5


def test_a_malformed_allow_list_does_not_start_the_daemon(tmp_path):
    spec = {"command": sys.executable, "args": ["-c", "pass"], "socket": str(tmp_path / "x.sock"),
            "allowed_tools": "echo"}
    assert mcp.serve_daemon("files", spec) == 2
    assert not (tmp_path / "x.sock").exists()


@pytest.mark.parametrize("stale", [False, True])
def test_spawn_false_reports_a_missing_daemon_instead_of_starting_one(monkeypatch, stale):
    sock = Path(tempfile.mkdtemp(dir="/tmp")) / "x.sock"          # tmp_path is too long for a socket on macOS
    if stale:                                        # a socket file left behind by a daemon that has exited
        s = socket.socket(socket.AF_UNIX)
        s.bind(str(sock))
        s.close()
    monkeypatch.setattr(mcp.subprocess, "Popen", lambda *a, **k: pytest.fail("must not start a daemon"))
    client = mcp.PersistentClient("files", {"command": "x", "persistent": True, "spawn": False, "socket": str(sock)})
    with pytest.raises(mcp.McpError, match="not running"), client:
        pass
    assert sock.exists() == stale                    # left for its owner, not unlinked from inside a sandbox
