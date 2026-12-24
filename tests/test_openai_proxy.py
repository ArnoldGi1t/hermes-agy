"""Offline unit tests for agy_at_home.openai_proxy."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from agy_at_home import config, openai_proxy, runner


class TestOpenAIProxyHelpers(unittest.TestCase):
    def test_resolve_model(self) -> None:
        self.assertEqual(openai_proxy.resolve_model("best"), "best")
        self.assertEqual(openai_proxy.resolve_model("agy-at-home/fast"), "fast")
        self.assertEqual(openai_proxy.resolve_model("agy/code"), "code")
        self.assertEqual(openai_proxy.resolve_model("neon-high"), "deep")
        self.assertEqual(openai_proxy.resolve_model("deep:medium"), "deep")
        self.assertEqual(openai_proxy.resolve_model("agy-at-home/best:low"), "best")
        self.assertEqual(openai_proxy.resolve_model("unknown-model", default_model="deep"), "deep")

    def test_resolve_thinking(self) -> None:
        self.assertEqual(openai_proxy.resolve_thinking({"reasoning_effort": "high"}), "high")
        self.assertEqual(openai_proxy.resolve_thinking({"reasoning_effort": "xhigh"}), "high")
        self.assertEqual(openai_proxy.resolve_thinking({"reasoning_effort": "minimal"}), "low")
        self.assertEqual(openai_proxy.resolve_thinking({"reasoning_effort": "none"}), "low")
        self.assertEqual(openai_proxy.resolve_thinking({"reasoning": {"effort": "medium"}}), "medium")
        self.assertEqual(openai_proxy.resolve_thinking({}, requested_model="neon-high"), "high")
        self.assertEqual(openai_proxy.resolve_thinking({}, requested_model="deep:medium"), "medium")
        # Explicit reasoning_effort takes precedence over model suffix
        self.assertEqual(
            openai_proxy.resolve_thinking({"reasoning_effort": "low"}, requested_model="neon-high"),
            "low",
        )
        self.assertEqual(
            openai_proxy.resolve_thinking({}, requested_model="best", default_thinking="medium"),
            "medium",
        )

    def test_content_to_text(self) -> None:
        self.assertEqual(openai_proxy.content_to_text("hello"), "hello")
        self.assertEqual(
            openai_proxy.content_to_text([{"type": "text", "text": "line 1"}, {"type": "text", "text": "line 2"}]),
            "line 1\nline 2",
        )

    def test_build_prompt_strips_system_and_handles_continuation(self) -> None:
        msgs = [
            {"role": "system", "content": "huge system prompt"},
            {"role": "user", "content": "what os am i using?"},
        ]
        self.assertEqual(openai_proxy.build_prompt(msgs, continuing=False), "what os am i using?")

        msgs2 = msgs + [
            {"role": "assistant", "content": "Debian Linux"},
            {"role": "user", "content": "which kernel?"},
        ]
        self.assertEqual(openai_proxy.build_prompt(msgs2, continuing=True), "which kernel?")
        fresh = openai_proxy.build_prompt(msgs2, continuing=False)
        self.assertIn("Debian Linux", fresh)
        self.assertIn("which kernel?", fresh)


class TestOpenAIProxyServer(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmp.name) / "ws"
        self.sess_dir = Path(self.tmp.name) / "sessions"
        self.sess_dir.mkdir(parents=True, exist_ok=True)
        self.orig_sess_dir = config.SESS_DIR
        config.SESS_DIR = self.sess_dir

        self.calls: list[tuple[str, str, str | None, bool, str]] = []

        async def fake_run_turn(session: runner.Session, text: str, sink: runner.Sink) -> str:
            self.calls.append((session.id, session.model, session.thinking, session.started, text))
            session.started = True
            session.chat = "https://gemini.google.com/app/deadbeef"
            session.qids.append(f"q{len(self.calls)}")
            session.save()
            await sink.answer(f"reply:{session.model}:{text}", session.chat)
            return "end_turn"

        self.patcher = mock.patch.object(runner, "run_turn", side_effect=fake_run_turn)
        self.patcher.start()

        cfg = openai_proxy.ProxyConfig(
            host="127.0.0.1",
            port=0,
            cwd=str(self.workspace),
            default_model="best",
            keepalive_seconds=0.05,
        )
        self.server = openai_proxy.create_server(cfg)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.patcher.stop()
        config.SESS_DIR = self.orig_sess_dir
        self.tmp.cleanup()

    def _get(self, path: str) -> dict:
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _post(self, path: str, body: dict) -> tuple[int, str]:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8")

    def test_health_and_models(self) -> None:
        health = self._get("/health")
        self.assertTrue(health["ok"])
        models = self._get("/v1/models")
        ids = [m["id"] for m in models["data"]]
        self.assertIn("best", ids)
        self.assertIn("fast", ids)

    def test_sync_completion_and_session_continuation(self) -> None:
        code, raw = self._post(
            "/v1/chat/completions",
            {
                "model": "fast",
                "messages": [
                    {"role": "system", "content": "ignored"},
                    {"role": "user", "content": "first question"},
                ],
                "stream": False,
            },
        )
        self.assertEqual(code, 200)
        data = json.loads(raw)
        self.assertEqual(data["choices"][0]["message"]["content"], "reply:fast:first question")

        # Second turn with same first user message reuses session and sends only latest user prompt
        code2, raw2 = self._post(
            "/v1/chat/completions",
            {
                "model": "best",
                "messages": [
                    {"role": "system", "content": "ignored"},
                    {"role": "user", "content": "first question"},
                    {"role": "assistant", "content": "reply:fast:first question"},
                    {"role": "user", "content": "second question"},
                ],
                "stream": False,
            },
        )
        self.assertEqual(code2, 200)
        data2 = json.loads(raw2)
        self.assertEqual(data2["choices"][0]["message"]["content"], "reply:best:second question")
        self.assertEqual(self.calls[0][0], self.calls[1][0])
        self.assertFalse(self.calls[0][3])
        self.assertTrue(self.calls[1][3])

    def test_reasoning_effort_forwarded_to_session_thinking(self) -> None:
        code, raw = self._post(
            "/v1/chat/completions",
            {
                "model": "best",
                "reasoning_effort": "high",
                "messages": [{"role": "user", "content": "deep audit"}],
                "stream": False,
            },
        )
        self.assertEqual(code, 200)
        self.assertEqual(self.calls[-1][1], "best")
        self.assertEqual(self.calls[-1][2], "high")

        code2, raw2 = self._post(
            "/v1/chat/completions",
            {
                "model": "neon-medium",
                "messages": [{"role": "user", "content": "medium check"}],
                "stream": False,
            },
        )
        self.assertEqual(code2, 200)
        self.assertEqual(self.calls[-1][1], "deep")
        self.assertEqual(self.calls[-1][2], "medium")

    def test_streaming_completion(self) -> None:
        code, raw = self._post(
            "/v1/chat/completions",
            {
                "model": "best",
                "messages": [{"role": "user", "content": "stream test"}],
                "stream": True,
            },
        )
        self.assertEqual(code, 200)
        self.assertIn("data: [DONE]", raw)
        chunks = [
            json.loads(line[len("data: "):])
            for line in raw.splitlines()
            if line.startswith("data: ") and line != "data: [DONE]"
        ]
        content = "".join(c["choices"][0]["delta"].get("content", "") for c in chunks)
        self.assertEqual(content, "reply:best:stream test")
        self.assertEqual(chunks[-1]["choices"][0]["finish_reason"], "stop")

    def test_session_title_request_handled_locally(self) -> None:
        code, raw = self._post(
            "/v1/chat/completions",
            {
                "model": "best",
                "messages": [
                    {"role": "system", "content": "You name chat sessions."},
                    {"role": "user", "content": "What is the current effort level for this session"},
                ],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "session_title",
                        "strict": True,
                        "schema": {
                            "type": "object",
                            "properties": {"title": {"type": "string"}},
                            "required": ["title"],
                            "additionalProperties": False,
                        },
                    },
                },
                "stream": False,
            },
        )
        self.assertEqual(code, 200)
        data = json.loads(raw)
        payload = json.loads(data["choices"][0]["message"]["content"])
        self.assertEqual(payload["title"], "What is the current effort level for")
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
