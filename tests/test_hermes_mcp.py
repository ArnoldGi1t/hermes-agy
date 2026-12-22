"""Offline unit tests for `agy-at-home hermes-mcp` with a fake bridge (no browser, no network).

Run: python3 -m unittest tests.test_hermes_mcp -v
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

AGENT = Path(__file__).resolve().parent.parent / "bin" / "agy-at-home"

FAKE_BRIDGE = textwrap.dedent("""\
    #!/bin/bash
    me=$(basename "$PWD")
    echo "[agy-at-home] args: $*" >&2
    n=$(( $(cat "$AGY_AT_HOME_CACHE/n" 2>/dev/null || echo 0) + 1 ))
    mkdir -p "$AGY_AT_HOME_CACHE"
    echo $n > "$AGY_AT_HOME_CACHE/n"
    echo "[agy-at-home 00:00:00] q$n: opening a new chat for $PWD" >&2
    echo "[agy-at-home] chat: https://gemini.google.com/app/fakehermes-$me" >&2
    q=$(cat)
    echo "$q" > "$AGY_AT_HOME_CACHE/last-question"
    q=$(echo "$q" | tail -n 1)
    sleep 0.2
    L="$AGY_AT_HOME_ACTIVITY"
    echo "{\\"id\\":\\"$me-read\\",\\"tool\\":\\"read_file\\",\\"phase\\":\\"start\\",\\"args\\":{\\"path\\":\\"$PWD/app.py\\"}}" >> "$L"
    echo "{\\"id\\":\\"$me-read\\",\\"tool\\":\\"read_file\\",\\"phase\\":\\"end\\",\\"ok\\":true,\\"preview\\":\\"ok\\"}" >> "$L"
    if [ "$q" = "slow" ]; then
        sleep 2.0
    elif [ "$q" = "veryslow" ]; then
        sleep 30
    else
        sleep 0.4
    fi
    [ "$q" = "fail" ] && { echo "[agy-at-home] error: boom" >&2; exit 3; }
    echo "hermes answer: $q"
""")


class MCPClient:
    """Minimal JSON-RPC 2.0 stdio client for testing `agy-at-home hermes-mcp`."""

    def __init__(self, env: dict[str, str]) -> None:
        self.p = subprocess.Popen(
            [str(AGENT), "hermes-mcp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        self.raw_stdout_lines: list[str] = []
        self.n = 0

    def rpc(self, method: str, params: dict | None = None) -> dict:
        self.n += 1
        mid = self.n
        req = {"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}}
        assert self.p.stdin is not None and self.p.stdout is not None
        self.p.stdin.write(json.dumps(req) + "\n")
        self.p.stdin.flush()
        while True:
            raw = self.p.stdout.readline()
            if not raw:
                stderr = self.p.stderr.read() if self.p.stderr else ""
                raise AssertionError(f"MCP server closed stdout early. stderr={stderr!r}")
            self.raw_stdout_lines.append(raw)
            msg = json.loads(raw)
            if msg.get("id") == mid:
                return msg

    def notify(self, method: str, params: dict | None = None) -> None:
        assert self.p.stdin is not None
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method, "params": params or {}}) + "\n")
        self.p.stdin.flush()

    def call_tool(self, name: str, arguments: dict | None = None) -> tuple[dict, bool]:
        resp = self.rpc("tools/call", {"name": name, "arguments": arguments or {}})
        if "error" in resp:
            raise AssertionError(f"Unexpected JSON-RPC error for {name}: {resp['error']}")
        result = resp["result"]
        content = result["content"]
        self.assert_text = content[0]["text"]
        return json.loads(self.assert_text), bool(result.get("isError", False))

    def close(self) -> tuple[int, str]:
        assert self.p.stdin is not None
        self.p.stdin.close()
        rc = self.p.wait(timeout=15)
        stderr = self.p.stderr.read() if self.p.stderr else ""
        if self.p.stdout:
            self.p.stdout.close()
        if self.p.stderr:
            self.p.stderr.close()
        return rc, stderr


class HermesMCPTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.proj = self.tmp / "proj"
        self.proj.mkdir()
        fake = self.tmp / "fake-bridge"
        fake.write_text(FAKE_BRIDGE)
        fake.chmod(0o755)
        browser = self.tmp / "fake-browser"
        browser.write_text('#!/bin/bash\necho "$*" >> "%s"\n' % (self.tmp / "browser.log"))
        browser.chmod(0o755)
        self.env = dict(
            {k: v for k, v in os.environ.items() if not k.startswith("AGY_AT_HOME_")},
            AGY_AT_HOME_BRIDGE=str(fake),
            AGY_AT_HOME_ACTIVITY=str(self.tmp / "activity.jsonl"),
            AGY_AT_HOME_CACHE=str(self.tmp / "cache"),
            AGY_AT_HOME_AGENT_BROWSER=str(browser),
            AGY_AT_HOME_CDP_PORT="1",
            AGY_AT_HOME_CONFIG=str(self.tmp / "no-config"),
            AGY_AT_HOME_SERVER_UNIT="agyh-test-no-such-unit",
            AGY_AT_HOME_SERVER_ENV="/nonexistent/agy-at-home-test/server.env",
        )

    def _start(self) -> MCPClient:
        c = MCPClient(self.env)
        init = c.rpc("initialize", {"protocolVersion": "2024-11-05"})
        self.assertIn("result", init)
        self.assertEqual(init["result"]["serverInfo"]["name"], "agy-at-home")
        self.assertIn("tools", init["result"]["capabilities"])
        c.notify("notifications/initialized")
        return c

    def test_initialize_and_tools_list_schemas(self) -> None:
        c = self._start()
        ping = c.rpc("ping")
        self.assertEqual(ping["result"], {})
        tools_resp = c.rpc("tools/list")
        rc, _ = c.close()
        self.assertEqual(rc, 0)

        tools = tools_resp["result"]["tools"]
        names = [t["name"] for t in tools]
        self.assertEqual(
            names,
            ["web_ai_ask", "web_ai_status", "web_ai_cancel", "web_ai_sessions", "web_ai_health"],
        )
        for tool in tools:
            self.assertIn("description", tool)
            schema = tool["inputSchema"]
            self.assertEqual(schema["type"], "object")
            self.assertIn("properties", schema)
        ask_schema = next(t["inputSchema"] for t in tools if t["name"] == "web_ai_ask")
        self.assertEqual(ask_schema["required"], ["prompt"])
        self.assertEqual(set(ask_schema["properties"]["model"]["enum"]), {"best", "deep", "code", "fast", "auto"})

        # Verify every stdout line was valid JSON-RPC 2.0 (zero stray log noise).
        for raw in c.raw_stdout_lines:
            parsed = json.loads(raw)
            self.assertEqual(parsed.get("jsonrpc"), "2.0")

    def test_web_ai_ask_returns_answer_session_chat_and_tools(self) -> None:
        c = self._start()
        payload, is_err = c.call_tool("web_ai_ask", {"prompt": "hello hermes", "cwd": str(self.proj)})
        rc, _ = c.close()
        self.assertEqual(rc, 0)
        self.assertFalse(is_err)
        self.assertEqual(payload["status"], "completed")
        self.assertTrue(payload["session_id"].startswith("agyh-"))
        self.assertEqual(payload["answer"].strip(), "hermes answer: hello hermes")
        self.assertIn("fakehermes-proj", payload["chat_url"])
        self.assertEqual(payload["exit_code"], 0)
        tool_ids = [t["id"] for t in payload["tools"]]
        self.assertIn("proj-read", tool_ids)
        read_tool = next(t for t in payload["tools"] if t["id"] == "proj-read")
        self.assertEqual(read_tool["status"], "completed")
        self.assertTrue(read_tool["ok"])

    def test_async_fallback_and_status_polling(self) -> None:
        c = self._start()
        first, is_err = c.call_tool(
            "web_ai_ask",
            {"prompt": "slow", "cwd": str(self.proj), "wait_seconds": 0.2},
        )
        self.assertFalse(is_err)
        self.assertEqual(first["status"], "running")
        job_id = first["job_id"]
        self.assertTrue(job_id.startswith("job-"))
        self.assertTrue(first["session_id"].startswith("agyh-"))

        # List jobs when job_id is omitted.
        listing, list_err = c.call_tool("web_ai_status", {})
        self.assertFalse(list_err)
        self.assertTrue(any(j["job_id"] == job_id for j in listing["jobs"]))

        # Long-poll until completion.
        final, final_err = c.call_tool("web_ai_status", {"job_id": job_id, "wait_seconds": 15})
        rc, _ = c.close()
        self.assertEqual(rc, 0)
        self.assertFalse(final_err)
        self.assertEqual(final["status"], "completed")
        self.assertEqual(final["answer"].strip(), "hermes answer: slow")
        self.assertEqual(final["exit_code"], 0)

    def test_concurrent_run_rejected_for_same_cwd(self) -> None:
        c = self._start()
        first, err1 = c.call_tool(
            "web_ai_ask",
            {"prompt": "veryslow", "cwd": str(self.proj), "wait_seconds": 0.1},
        )
        self.assertFalse(err1)
        self.assertEqual(first["status"], "running")

        second, err2 = c.call_tool(
            "web_ai_ask",
            {"prompt": "second", "cwd": str(self.proj), "wait_seconds": 0.1},
        )
        self.assertTrue(err2)
        self.assertEqual(second["status"], "failed")
        self.assertEqual(second["error"], "active_run_conflict")
        self.assertEqual(second["active_job_id"], first["job_id"])

        # Clean up the running job via web_ai_cancel.
        cancelled, cancel_err = c.call_tool("web_ai_cancel", {"job_id": first["job_id"]})
        rc, _ = c.close()
        self.assertEqual(rc, 0)
        self.assertFalse(cancel_err)
        self.assertEqual(cancelled["status"], "cancelled")

    def test_web_ai_cancel_by_session_id(self) -> None:
        c = self._start()
        started, err1 = c.call_tool(
            "web_ai_ask",
            {"prompt": "veryslow", "cwd": str(self.proj), "wait_seconds": 0.1},
        )
        self.assertFalse(err1)
        self.assertEqual(started["status"], "running")

        cancelled, err2 = c.call_tool("web_ai_cancel", {"session_id": started["session_id"]})
        self.assertFalse(err2)
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(cancelled["job_id"], started["job_id"])

        status, _ = c.call_tool("web_ai_status", {"job_id": started["job_id"]})
        rc, _ = c.close()
        self.assertEqual(rc, 0)
        self.assertEqual(status["status"], "cancelled")

    def test_web_ai_sessions_lists_persisted_sessions(self) -> None:
        c = self._start()
        res, is_err = c.call_tool("web_ai_ask", {"prompt": "first turn", "cwd": str(self.proj), "model": "fast"})
        self.assertFalse(is_err)
        sid = res["session_id"]

        listed, list_err = c.call_tool("web_ai_sessions", {})
        rc, _ = c.close()
        self.assertEqual(rc, 0)
        self.assertFalse(list_err)
        self.assertEqual(len(listed["sessions"]), 1)
        item = listed["sessions"][0]
        self.assertEqual(item["session_id"], sid)
        self.assertEqual(item["cwd"], str(self.proj))
        self.assertEqual(item["model"], "fast")
        self.assertIn("fakehermes-proj", item["chat_url"])
        self.assertEqual(item["turn_count"], 1)


if __name__ == "__main__":
    unittest.main()
