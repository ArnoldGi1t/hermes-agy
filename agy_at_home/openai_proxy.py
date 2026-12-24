"""Local OpenAI-compatible HTTP proxy for AGY at Home.

Exposes POST /v1/chat/completions, GET /v1/models, and GET /health on
127.0.0.1 (default port 8792) using only the Python standard library so
clients like Hermes Agent can use AGY at Home directly as their primary
model via `provider: "custom"`.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import os
import re
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from agy_at_home import VERSION, config, runner
from agy_at_home.runner import Session, Sink, normalize_cwd, valid_sid

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8792
DEFAULT_KEEPALIVE_SECONDS = 10.0
DEFAULT_WORKSPACE = Path.home() / ".hermes" / "agy-proxy-workspace"

_MODEL_PREFIXES = ("agy-at-home/", "agy_at_home/", "agy/")


@dataclasses.dataclass
class ProxyConfig:
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    cwd: str = ""
    default_model: str = "best"
    default_thinking: str | None = None
    task: bool = True
    window: str | None = None
    timeout: str | None = None
    account: str | None = None
    keepalive_seconds: float = DEFAULT_KEEPALIVE_SECONDS


class _ProxySink(Sink):
    def __init__(self) -> None:
        self.answer_text: str = ""
        self.chat_url: str | None = None
        self.failed_code: int | None = None
        self.failed_hint: str = ""
        self.stderr_tail: list[str] = []
        self.partial: str = ""

    async def answer(self, text: str, chat: str | None) -> None:
        self.answer_text = text
        self.chat_url = chat

    async def failed(self, code: int, hint: str, stderr_tail: list[str], partial: str) -> None:
        self.failed_code = code
        self.failed_hint = hint
        self.stderr_tail = list(stderr_tail)
        self.partial = partial


_MODEL_ALIASES = {"neon": "deep", "hydrogen": "fast"}


def _split_model_spec(requested: str | None) -> tuple[str, str | None]:
    """Split a model name into (base_model, suffix_thinking) after stripping known prefixes."""
    lower = (requested or "").strip().lower()
    for prefix in _MODEL_PREFIXES:
        if lower.startswith(prefix):
            lower = lower[len(prefix):]
            break
    if not lower:
        return "", None
    if ":" in lower:
        base, suffix = lower.rsplit(":", 1)
        level = config.normalize_thinking(suffix)
        if level:
            return base, level
    for sep in ("-", "_"):
        if sep in lower:
            base, suffix = lower.rsplit(sep, 1)
            level = config.normalize_thinking(suffix)
            if level and (base in config.VALID_MODELS or base in _MODEL_ALIASES):
                return base, level
    return lower, None


def resolve_model(requested: str | None, default_model: str = "best") -> str:
    """Map an OpenAI model name to a valid AGY at Home model preset."""
    base, _ = _split_model_spec(requested)
    base = _MODEL_ALIASES.get(base, base)
    if base in config.VALID_MODELS:
        return base
    fallback = (default_model or config.current_default_model() or "best").strip().lower()
    return fallback if fallback in config.VALID_MODELS else "best"


def resolve_thinking(
    req: dict[str, Any],
    requested_model: str | None = None,
    default_thinking: str | None = None,
) -> str | None:
    """Resolve thinking level (low|medium|high) from an OpenAI chat completion request.

    Checks `reasoning_effort`, nested `reasoning.effort`, model suffixes/aliases
    (e.g. `neon-high`, `deep:medium`), and finally the proxy/config default.
    """
    level = config.normalize_thinking(req.get("reasoning_effort"))
    if level:
        return level
    reasoning = req.get("reasoning")
    if isinstance(reasoning, dict):
        level = config.normalize_thinking(reasoning.get("effort"))
        if level:
            return level
    _, model_level = _split_model_spec(requested_model)
    if model_level:
        return model_level
    return config.normalize_thinking(default_thinking) or config.current_default_thinking()


def content_to_text(content: Any) -> str:
    """Flatten an OpenAI message `content` (string or list of content parts) to text."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if item.get("type") == "text" and isinstance(item.get("text"), str):
                    parts.append(item["text"])
                elif isinstance(item.get("content"), str):
                    parts.append(item["content"])
        return "\n".join(p for p in parts if p)
    return str(content)


def _is_session_title_request(req: dict[str, Any]) -> bool:
    """Return True for Hermes-style background session_title JSON-schema requests."""
    rf = req.get("response_format")
    if not isinstance(rf, dict) or rf.get("type") != "json_schema":
        return False
    js = rf.get("json_schema")
    return isinstance(js, dict) and js.get("name") == "session_title"


def _derive_local_title(messages: list[dict[str, Any]]) -> str:
    """Build a short deterministic title locally without opening a browser session."""
    text = ""
    for msg in reversed(messages):
        if str(msg.get("role") or "").strip().lower() == "user":
            text = content_to_text(msg.get("content")).strip()
            if text:
                break
    cleaned = re.sub(r"\s+", " ", text).strip()
    if not cleaned:
        return "New conversation"
    words = cleaned.split(" ")
    title = " ".join(words[:7])
    if len(title) > 60:
        title = title[:57].rstrip() + "..."
    return title


def derive_session_id(messages: list[dict[str, Any]], explicit_sid: str | None = None) -> str:
    """Return a valid AGY at Home session ID for an OpenAI message history."""
    if explicit_sid:
        cleaned = re.sub(r"[^A-Za-z0-9_-]", "_", explicit_sid.strip())[:60]
        if cleaned and valid_sid(cleaned):
            return cleaned
    for msg in messages:
        if msg.get("role") == "user":
            first_text = content_to_text(msg.get("content")).strip()
            if first_text:
                digest = hashlib.sha256(first_text.encode("utf-8")).hexdigest()[:12]
                return f"oai_{digest}"
    return f"oai_{uuid.uuid4().hex[:12]}"


def build_prompt(messages: list[dict[str, Any]], continuing: bool) -> str:
    """Convert OpenAI chat messages into a clean prompt for AGY at Home.

    Intentionally omits large client system prompts (which describe client-side
    tools unavailable to the web AI) so the web AI answers directly using its
    own AGY at Home tools.
    """
    non_system: list[tuple[str, str]] = []
    for msg in messages:
        role = str(msg.get("role") or "").strip().lower()
        if role == "system" or role == "developer":
            continue
        text = content_to_text(msg.get("content")).strip()
        if text:
            non_system.append((role, text))

    if not non_system:
        # Fallback if a client sent only system messages.
        for msg in reversed(messages):
            text = content_to_text(msg.get("content")).strip()
            if text:
                return text
        return ""

    if continuing:
        for role, text in reversed(non_system):
            if role == "user":
                return text
        return non_system[-1][1]

    if len(non_system) == 1:
        return non_system[0][1]

    # Starting a fresh session with prior history already in `messages`:
    # include recent prior turns compactly, then the latest user message.
    prior = non_system[:-1][-6:]
    latest_role, latest_text = non_system[-1]
    lines = ["(Earlier messages in this conversation for context:)"]
    for role, text in prior:
        label = "User" if role == "user" else "Assistant" if role == "assistant" else role.capitalize()
        clipped = text if len(text) <= 2000 else text[:2000] + "..."
        lines.append(f"{label}: {clipped}")
    lines.append("")
    if latest_role == "user":
        lines.append(latest_text)
    else:
        lines.append(f"{latest_role.capitalize()}: {latest_text}")
    return "\n".join(lines)


class _CwdLocks:
    """Per-directory locks so concurrent requests on the same workspace serialize cleanly."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}

    def get(self, cwd: str) -> threading.Lock:
        key = os.path.normpath(cwd)
        with self._guard:
            lock = self._locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._locks[key] = lock
            return lock


def _log(msg: str) -> None:
    ts = time.strftime("%H:%M:%S")
    print(f"[{ts}] openai-proxy: {msg}", file=sys.stderr, flush=True)


def _default_workspace(configured_cwd: str) -> str:
    raw = (configured_cwd or os.environ.get("AGY_AT_HOME_PROXY_CWD") or "").strip()
    if raw:
        p = Path(normalize_cwd(raw) or raw).expanduser()
    else:
        p = DEFAULT_WORKSPACE
    p.mkdir(parents=True, exist_ok=True)
    return str(p)


def _models_payload() -> dict[str, Any]:
    now = int(time.time())
    model_ids = [*config.VALID_MODELS, *(f"neon-{lvl}" for lvl in config.VALID_THINKING)]
    return {
        "object": "list",
        "data": [
            {
                "id": m,
                "object": "model",
                "created": now,
                "owned_by": "agy-at-home",
            }
            for m in model_ids
        ],
    }


def _completion_payload(completion_id: str, model: str, answer: str) -> dict[str, Any]:
    return {
        "id": completion_id,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": answer},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        },
    }


def _sse_chunk(
    completion_id: str,
    model: str,
    delta: dict[str, Any],
    finish_reason: str | None = None,
) -> bytes:
    payload = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "delta": delta,
                "finish_reason": finish_reason,
            }
        ],
    }
    return f"data: {json.dumps(payload)}\n\n".encode("utf-8")


async def _run_with_keepalive(
    session: Session,
    prompt: str,
    sink: _ProxySink,
    keepalive_cb: Callable[[], None] | None,
    keepalive_seconds: float,
) -> str:
    turn_task = asyncio.create_task(runner.run_turn(session, prompt, sink))
    if keepalive_cb is None or keepalive_seconds <= 0:
        return await turn_task

    try:
        while not turn_task.done():
            try:
                return await asyncio.wait_for(asyncio.shield(turn_task), timeout=keepalive_seconds)
            except asyncio.TimeoutError:
                try:
                    keepalive_cb()
                except OSError:
                    runner.cancel(session)
                    await turn_task
                    return "cancelled"
        return await turn_task
    except Exception:
        runner.cancel(session)
        raise


def create_server(proxy_cfg: ProxyConfig) -> ThreadingHTTPServer:
    """Build a ThreadingHTTPServer configured with ProxyConfig."""
    workspace = _default_workspace(proxy_cfg.cwd)
    cwd_locks = _CwdLocks()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            _log(f"{self.address_string()} - {format % args}")

        def _send_json(self, status: int, body: dict[str, Any]) -> None:
            raw = json.dumps(body).encode("utf-8")
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(raw)
                self.wfile.flush()
            except OSError:
                return

        def _send_error_json(self, status: int, message: str, err_type: str = "invalid_request_error") -> None:
            self._send_json(status, {"error": {"message": message, "type": err_type}})

        def do_GET(self) -> None:
            path = urlparse(self.path).path.rstrip("/")
            if path == "/health":
                self._send_json(200, {
                    "ok": True,
                    "version": VERSION,
                    "host": proxy_cfg.host,
                    "port": proxy_cfg.port,
                    "default_model": proxy_cfg.default_model,
                    "default_thinking": proxy_cfg.default_thinking,
                    "cwd": workspace,
                })
                return
            if path in ("/v1/models", "/models"):
                self._send_json(200, _models_payload())
                return
            self._send_error_json(404, f"Unknown endpoint: {path}")

        def do_POST(self) -> None:
            path = urlparse(self.path).path.rstrip("/")
            if path not in ("/v1/chat/completions", "/chat/completions"):
                self._send_error_json(404, f"Unknown endpoint: {path}")
                return

            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                self._send_error_json(400, "Invalid Content-Length header")
                return

            raw_body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                req = json.loads(raw_body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as exc:
                self._send_error_json(400, f"Invalid JSON body: {exc}")
                return

            if not isinstance(req, dict):
                self._send_error_json(400, "Request body must be a JSON object")
                return

            messages = req.get("messages")
            if not isinstance(messages, list) or not messages:
                self._send_error_json(400, "`messages` must be a non-empty list")
                return

            stream = bool(req.get("stream", False))
            model = resolve_model(req.get("model"), proxy_cfg.default_model)
            thinking = resolve_thinking(req, req.get("model"), proxy_cfg.default_thinking)
            completion_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"

            if _is_session_title_request(req):
                title_json = json.dumps({"title": _derive_local_title(messages)})
                _log("handled session_title request locally without opening a browser session")
                if stream:
                    self._send_stream_text(completion_id, model, title_json)
                else:
                    self._send_json(200, _completion_payload(completion_id, model, title_json))
                return

            explicit_sid = self.headers.get("X-Session-Id") or (
                req.get("user") if isinstance(req.get("user"), str) else None
            )
            sid = derive_session_id(messages, explicit_sid)
            lock = cwd_locks.get(workspace)

            if stream:
                self._handle_stream(completion_id, sid, model, thinking, messages, lock)
            else:
                self._handle_sync(completion_id, sid, model, thinking, messages, lock)

        def _send_stream_text(self, completion_id: str, model: str, text: str) -> None:
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(_sse_chunk(completion_id, model, {"role": "assistant", "content": ""}, None))
                if text:
                    self.wfile.write(_sse_chunk(completion_id, model, {"content": text}, None))
                self.wfile.write(_sse_chunk(completion_id, model, {}, "stop"))
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except OSError:
                return

        def _execute_turn(
            self,
            sid: str,
            model: str,
            thinking: str | None,
            messages: list[dict[str, Any]],
            lock: threading.Lock,
            keepalive_cb: Callable[[], None] | None = None,
        ) -> tuple[str, _ProxySink]:
            with lock:
                if Session.exists(sid):
                    session = Session.load(sid, cwd=workspace)
                    session.model = model
                    session.thinking = thinking
                    session.task = proxy_cfg.task
                    session.window = proxy_cfg.window
                    session.timeout = proxy_cfg.timeout
                    session.account = proxy_cfg.account
                else:
                    session = Session(
                        id=sid,
                        cwd=workspace,
                        model=model,
                        thinking=thinking,
                        task=proxy_cfg.task,
                        window=proxy_cfg.window,
                        timeout=proxy_cfg.timeout,
                        account=proxy_cfg.account,
                    )

                prompt = build_prompt(messages, continuing=session.started)
                if not prompt:
                    sink = _ProxySink()
                    sink.failed_code = 2
                    sink.failed_hint = "empty prompt"
                    return "end_turn", sink

                sink = _ProxySink()
                _log(f"turn start sid={sid} model={model} thinking={thinking or 'default'} continuing={session.started}")
                status = asyncio.run(
                    _run_with_keepalive(
                        session,
                        prompt,
                        sink,
                        keepalive_cb,
                        proxy_cfg.keepalive_seconds,
                    )
                )
                _log(f"turn end sid={sid} status={status} failed={sink.failed_code}")
                return status, sink

        def _handle_sync(
            self,
            completion_id: str,
            sid: str,
            model: str,
            thinking: str | None,
            messages: list[dict[str, Any]],
            lock: threading.Lock,
        ) -> None:
            status, sink = self._execute_turn(sid, model, thinking, messages, lock)
            if status == "cancelled":
                self._send_error_json(499, "Turn cancelled", err_type="cancelled")
                return
            if sink.failed_code is not None:
                detail = f"AGY at Home failed (exit {sink.failed_code}: {sink.failed_hint})"
                if sink.stderr_tail:
                    detail += f" — {sink.stderr_tail[-1]}"
                self._send_error_json(502, detail, err_type="server_error")
                return
            self._send_json(200, _completion_payload(completion_id, model, sink.answer_text))

        def _handle_stream(
            self,
            completion_id: str,
            sid: str,
            model: str,
            thinking: str | None,
            messages: list[dict[str, Any]],
            lock: threading.Lock,
        ) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()

            write_lock = threading.Lock()

            def _write(chunk: bytes) -> None:
                with write_lock:
                    self.wfile.write(chunk)
                    self.wfile.flush()

            def _keepalive() -> None:
                _write(b": keepalive\n\n")

            try:
                _write(_sse_chunk(completion_id, model, {"role": "assistant", "content": ""}, None))
                status, sink = self._execute_turn(sid, model, thinking, messages, lock, keepalive_cb=_keepalive)
                if status == "cancelled":
                    return
                if sink.failed_code is not None:
                    text = f"[AGY at Home error (exit {sink.failed_code}): {sink.failed_hint}]"
                    if sink.stderr_tail:
                        text += f"\n{sink.stderr_tail[-1]}"
                else:
                    text = sink.answer_text
                if text:
                    _write(_sse_chunk(completion_id, model, {"content": text}, None))
                _write(_sse_chunk(completion_id, model, {}, "stop"))
                _write(b"data: [DONE]\n\n")
            except OSError:
                return

    return ThreadingHTTPServer((proxy_cfg.host, proxy_cfg.port), Handler)


def serve(proxy_cfg: ProxyConfig) -> int:
    server = create_server(proxy_cfg)
    _log(
        f"listening on http://{proxy_cfg.host}:{proxy_cfg.port}/v1 "
        f"(model={proxy_cfg.default_model}, cwd={_default_workspace(proxy_cfg.cwd)})"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        server.server_close()
    return 0
