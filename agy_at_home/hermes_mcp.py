"""MCP stdio bridge server exposing AGY at Home to Hermes Agent.

Stdlib only (JSON-RPC 2.0 over stdio). Strictly emits JSON-RPC messages on stdout;
all logs go to ~/.cache/agy-at-home/hermes-mcp.log (mode 600) or stderr.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from agy_at_home import VERSION, config, runner, system, tailscale
from agy_at_home.runner import Session, Sink, normalize_cwd, valid_sid

PROTOCOL_VERSION = "2024-11-05"
MAX_PROGRESS_LINES = 30
MAX_TOOLS = 50
MAX_STATUS_WAIT = 60

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "web_ai_ask",
        "description": (
            "Ask the web AI about a local project folder through AGY at Home. "
            "Supports both synchronous completion and non-blocking async handoff via wait_seconds."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {
                    "type": "string",
                    "description": "Question or task prompt to send to the web AI.",
                },
                "cwd": {
                    "type": "string",
                    "description": "Target project folder path (defaults to current working directory).",
                },
                "model": {
                    "type": "string",
                    "enum": list(config.VALID_MODELS),
                    "default": "best",
                    "description": "Model preset: best, deep, code, fast, or auto (default: best).",
                },
                "thinking": {
                    "type": "string",
                    "enum": list(config.VALID_THINKING),
                    "description": "Optional thinking level in Chat mode (task=false) for models that support it: low, medium, or high (ignored in Task mode).",
                },
                "session_id": {
                    "type": "string",
                    "description": "Optional existing session_id to continue a previous conversation.",
                },
                "task": {
                    "type": "boolean",
                    "default": True,
                    "description": "Enable Task mode (default: true).",
                },
                "wait_seconds": {
                    "type": "number",
                    "minimum": 0,
                    "description": (
                        "Optional max seconds to wait before returning {status: 'running', job_id, ...}. "
                        "Omit to wait until the turn finishes."
                    ),
                },
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "web_ai_status",
        "description": (
            "Check progress, recent tool calls, and final answer for a web_ai_ask job, "
            "or omit job_id to list active and recent jobs."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {
                    "type": "string",
                    "description": "Job ID returned by web_ai_ask. Omit to list active/recent jobs.",
                },
                "wait_seconds": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": MAX_STATUS_WAIT,
                    "default": 0,
                    "description": "Optional long-poll wait in seconds (0-60) for a running job to finish.",
                },
            },
        },
    },
    {
        "name": "web_ai_cancel",
        "description": "Cancel an active web AI run by job_id or session_id and close its browser tab.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {
                    "type": "string",
                    "description": "Active job ID to cancel.",
                },
                "session_id": {
                    "type": "string",
                    "description": "Session ID whose active run should be cancelled.",
                },
            },
        },
    },
    {
        "name": "web_ai_sessions",
        "description": "List saved AGY at Home sessions so prior conversations can be inspected or resumed.",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "web_ai_health",
        "description": (
            "Check Tailscale Funnel status, local/public MCP server health, browser/CDP availability, "
            "configured account, default model, and connector name."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
]


def _log(msg: str) -> None:
    """Write a private log line without ever touching stdout."""
    try:
        log_path = config.CACHE_DIR / "hermes-mcp.log"
        config.append_private(log_path, f"{time.strftime('%F %T')} [{os.getpid()}] {msg}\n")
    except OSError:
        pass


def _summarize_tool_args(rec: dict[str, Any]) -> dict[str, Any]:
    """Return a compact, safe summary of tool arguments for status output."""
    args = rec.get("args") or {}
    if not isinstance(args, dict):
        return {}
    out: dict[str, Any] = {}
    for key in ("path", "cwd", "pattern", "command", "name"):
        val = args.get(key)
        if isinstance(val, str) and val:
            out[key] = val[:200]
    return out


class HermesSink(Sink):
    """Captures progress, tool activity, answer, and failure info for a Hermes job."""

    def __init__(self, job: "Job") -> None:
        self.job = job
        self._tool_index: dict[str, int] = {}

    async def progress(self, line: str) -> None:
        self.job.progress_tail.append(line)
        del self.job.progress_tail[:-MAX_PROGRESS_LINES]
        if self.job.session.chat:
            self.job.chat_url = self.job.session.chat

    async def tool_start(self, rec: dict) -> None:
        rid = str(rec.get("id") or "")
        entry = {
            "id": rid,
            "tool": rec.get("tool", "?"),
            "args": _summarize_tool_args(rec),
            "status": "in_progress",
            "ok": None,
            "preview": "",
        }
        self._tool_index[rid] = len(self.job.tools)
        self.job.tools.append(entry)
        if len(self.job.tools) > MAX_TOOLS:
            dropped = len(self.job.tools) - MAX_TOOLS
            del self.job.tools[:dropped]
            self._tool_index = {
                t["id"]: idx for idx, t in enumerate(self.job.tools) if t.get("id")
            }

    async def tool_end(self, rec: dict) -> None:
        rid = str(rec.get("id") or "")
        idx = self._tool_index.get(rid)
        if idx is not None and 0 <= idx < len(self.job.tools):
            entry = self.job.tools[idx]
            entry["status"] = "completed" if rec.get("ok") else "failed"
            entry["ok"] = bool(rec.get("ok"))
            entry["preview"] = str(rec.get("preview") or "")[:300]

    async def answer(self, text: str, chat: str | None) -> None:
        self.job.answer = text
        if chat:
            self.job.chat_url = chat
        self.job.exit_code = 0
        self.job.hint = ""

    async def failed(self, code: int, hint: str, stderr_tail: list[str], partial: str) -> None:
        self.job.exit_code = code
        self.job.hint = hint
        if stderr_tail:
            self.job.progress_tail = list(stderr_tail[-MAX_PROGRESS_LINES:])
        if partial.strip():
            self.job.answer = partial


@dataclasses.dataclass
class Job:
    job_id: str
    session: Session
    cwd: str
    started_at: float
    status: str = "running"  # running | completed | failed | cancelled
    answer: str = ""
    chat_url: str | None = None
    progress_tail: list[str] = dataclasses.field(default_factory=list)
    tools: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    exit_code: int | None = None
    hint: str = ""
    finished_at: float | None = None
    task: asyncio.Task[None] | None = None
    done: asyncio.Event = dataclasses.field(default_factory=asyncio.Event)

    def to_payload(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "session_id": self.session.id,
            "job_id": self.job_id,
            "cwd": self.cwd,
            "model": self.session.model,
            "thinking": self.session.thinking,
            "answer": self.answer,
            "chat_url": self.chat_url or self.session.chat,
            "progress_tail": list(self.progress_tail),
            "tools": list(self.tools),
            "exit_code": self.exit_code,
            "hint": self.hint,
        }


class HermesMCPServer:
    """Stateful MCP server wrapping agy_at_home.runner for Hermes Agent."""

    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}
        self._out_lock = asyncio.Lock()

    def _active_job_for_cwd(self, norm_cwd: str) -> Job | None:
        for job in self.jobs.values():
            if job.status == "running" and job.cwd == norm_cwd:
                return job
        return None

    def _external_active_run_for_cwd(self, norm_cwd: str) -> str | None:
        our_keys = {j.session.run_key for j in self.jobs.values() if j.status == "running" and j.session.run_key}
        for key, run_cwd in runner.active_runs().items():
            if key not in our_keys and os.path.normpath(run_cwd) == norm_cwd:
                return key
        return None

    async def _run_job(self, job: Job, prompt: str) -> None:
        sink = HermesSink(job)
        try:
            stop_reason = await runner.run_turn(job.session, prompt, sink)
            if stop_reason == "cancelled":
                job.status = "cancelled"
                if job.exit_code is None:
                    job.exit_code = 130
                    job.hint = "cancelled"
            elif job.exit_code == 0:
                job.status = "completed"
            else:
                job.status = "failed"
                if job.exit_code is None:
                    job.exit_code = 1
                    job.hint = job.hint or runner.EXIT_HINTS.get(1, "error")
        except Exception as exc:
            _log(f"job {job.job_id} crashed: {type(exc).__name__}: {exc}")
            job.status = "failed"
            job.exit_code = 1
            job.hint = f"{type(exc).__name__}: {exc}"
        finally:
            job.finished_at = time.time()
            job.done.set()

    async def tool_web_ai_ask(self, args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        prompt = args.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            return {"status": "failed", "error": "invalid_prompt", "message": "prompt must be a non-empty string"}, True

        raw_cwd = args.get("cwd")
        if raw_cwd is None or raw_cwd == "":
            resolved_cwd = os.path.normpath(os.getcwd())
        elif isinstance(raw_cwd, str):
            norm = normalize_cwd(raw_cwd) or raw_cwd
            resolved_cwd = os.path.normpath(str(Path(norm).expanduser().resolve()))
        else:
            return {"status": "failed", "error": "invalid_cwd", "message": "cwd must be a string path"}, True

        if not Path(resolved_cwd).is_dir():
            return {
                "status": "failed",
                "error": "invalid_cwd",
                "message": f"cwd is not an existing directory: {resolved_cwd}",
            }, True

        model = args.get("model")
        if model is None:
            model = "best"
        elif not isinstance(model, str) or model.strip().lower() not in config.VALID_MODELS:
            return {
                "status": "failed",
                "error": "invalid_model",
                "message": f"model must be one of: {', '.join(config.VALID_MODELS)}",
            }, True
        else:
            model = model.strip().lower()

        raw_thinking = args.get("thinking")
        thinking: str | None = None
        if raw_thinking is not None:
            thinking = config.normalize_thinking(raw_thinking) if isinstance(raw_thinking, str) else None
            if thinking is None:
                return {
                    "status": "failed",
                    "error": "invalid_thinking",
                    "message": f"thinking must be one of: {', '.join(config.VALID_THINKING)}",
                }, True

        task_flag = args.get("task", True)
        if not isinstance(task_flag, bool):
            return {"status": "failed", "error": "invalid_task", "message": "task must be a boolean"}, True

        wait_seconds = args.get("wait_seconds")
        if wait_seconds is not None:
            if not isinstance(wait_seconds, (int, float)) or isinstance(wait_seconds, bool) or wait_seconds < 0:
                return {
                    "status": "failed",
                    "error": "invalid_wait_seconds",
                    "message": "wait_seconds must be a non-negative number",
                }, True

        sid = args.get("session_id")
        if sid is not None:
            if not valid_sid(sid):
                return {"status": "failed", "error": "invalid_session_id", "message": f"invalid session_id: {sid!r}"}, True
            if Session.exists(sid):
                session = Session.load(sid, resolved_cwd)
                if args.get("model") is not None:
                    session.model = model
                if raw_thinking is not None:
                    session.thinking = thinking
            else:
                session = Session(id=sid, cwd=resolved_cwd, model=model, thinking=thinking, started=False)
        else:
            sid = "agyh-" + uuid.uuid4().hex[:12]
            session = Session(id=sid, cwd=resolved_cwd, model=model, thinking=thinking, started=False)
        session.task = task_flag

        # Enforce one active run per folder (cwd).
        existing_job = self._active_job_for_cwd(resolved_cwd)
        if existing_job is not None:
            return {
                "status": "failed",
                "error": "active_run_conflict",
                "message": f"A run is already active for folder {resolved_cwd} (job_id={existing_job.job_id}).",
                "cwd": resolved_cwd,
                "active_job_id": existing_job.job_id,
                "active_session_id": existing_job.session.id,
            }, True
        external_key = self._external_active_run_for_cwd(resolved_cwd)
        if external_key is not None:
            return {
                "status": "failed",
                "error": "active_run_conflict",
                "message": f"Another agy-at-home process is already active for folder {resolved_cwd}.",
                "cwd": resolved_cwd,
            }, True

        job_id = "job-" + uuid.uuid4().hex[:12]
        job = Job(job_id=job_id, session=session, cwd=resolved_cwd, started_at=time.time())
        self.jobs[job_id] = job
        job.task = asyncio.create_task(self._run_job(job, prompt))
        _log(f"started {job_id} session={session.id} cwd={resolved_cwd} model={session.model}")

        if wait_seconds is None:
            await job.done.wait()
        elif wait_seconds > 0:
            try:
                await asyncio.wait_for(job.done.wait(), timeout=float(wait_seconds))
            except asyncio.TimeoutError:
                pass
        else:
            # Let the task start executing before returning running status.
            await asyncio.sleep(0)

        payload = job.to_payload()
        return payload, (job.status == "failed")

    async def tool_web_ai_status(self, args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        job_id = args.get("job_id")
        wait_seconds = args.get("wait_seconds", 0)
        if not isinstance(wait_seconds, (int, float)) or isinstance(wait_seconds, bool) or wait_seconds < 0:
            return {
                "status": "failed",
                "error": "invalid_wait_seconds",
                "message": "wait_seconds must be a non-negative number",
            }, True
        wait_seconds = min(float(wait_seconds), float(MAX_STATUS_WAIT))

        if not job_id:
            items = [
                {
                    "job_id": j.job_id,
                    "session_id": j.session.id,
                    "cwd": j.cwd,
                    "model": j.session.model,
                    "status": j.status,
                    "started_at": j.started_at,
                    "finished_at": j.finished_at,
                    "chat_url": j.chat_url or j.session.chat,
                }
                for j in sorted(self.jobs.values(), key=lambda x: x.started_at, reverse=True)
            ]
            return {"jobs": items}, False

        if not isinstance(job_id, str) or job_id not in self.jobs:
            return {"status": "failed", "error": "unknown_job", "message": f"unknown job_id: {job_id!r}"}, True

        job = self.jobs[job_id]
        if job.status == "running" and wait_seconds > 0:
            try:
                await asyncio.wait_for(job.done.wait(), timeout=wait_seconds)
            except asyncio.TimeoutError:
                pass

        return job.to_payload(), (job.status == "failed")

    async def tool_web_ai_cancel(self, args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        job_id = args.get("job_id")
        session_id = args.get("session_id")
        if not job_id and not session_id:
            return {
                "status": "failed",
                "error": "missing_identifier",
                "message": "Provide either job_id or session_id to cancel.",
            }, True

        target: Job | None = None
        if isinstance(job_id, str) and job_id:
            target = self.jobs.get(job_id)
        elif isinstance(session_id, str) and session_id:
            for j in reversed(list(self.jobs.values())):
                if j.session.id == session_id and j.status == "running":
                    target = j
                    break
            if target is None:
                for j in reversed(list(self.jobs.values())):
                    if j.session.id == session_id:
                        target = j
                        break

        if target is None:
            return {
                "status": "failed",
                "error": "not_found",
                "message": "No matching job found for the given job_id/session_id.",
            }, True

        if target.status != "running":
            return {
                "status": target.status,
                "job_id": target.job_id,
                "session_id": target.session.id,
                "message": f"Job is already {target.status}.",
            }, False

        _log(f"cancelling {target.job_id} session={target.session.id}")
        runner.cancel(target.session)
        try:
            await asyncio.wait_for(target.done.wait(), timeout=10.0)
        except asyncio.TimeoutError:
            target.status = "cancelled"
            target.exit_code = 130
            target.hint = "cancelled"
        return {
            "status": target.status,
            "job_id": target.job_id,
            "session_id": target.session.id,
            "message": "Cancelled active run and closed browser tab.",
        }, False

    async def tool_web_ai_sessions(self, args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        sess_dir = config.SESS_DIR
        sessions_list: list[dict[str, Any]] = []
        if sess_dir.is_dir():
            files = sorted(sess_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
            for path in files:
                sid = path.stem
                if not valid_sid(sid):
                    continue
                try:
                    data = json.loads(path.read_text())
                except (OSError, ValueError):
                    continue
                if not isinstance(data, dict):
                    continue
                qids = data.get("qids") if isinstance(data.get("qids"), list) else []
                sessions_list.append({
                    "session_id": sid,
                    "cwd": data.get("cwd") or "",
                    "model": data.get("model") or config.current_default_model(),
                    "chat_url": data.get("chat"),
                    "turn_count": len(qids),
                    "started": bool(data.get("started", False)),
                })
        return {"sessions": sessions_list}, False

    async def tool_web_ai_health(self, args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        srv = config.server_install()
        srv_env = srv.get("env") or {}
        try:
            port = int(srv_env.get("PORT", str(system.DEFAULT_PORT)))
        except ValueError:
            port = system.DEFAULT_PORT
        configured_url = (srv_env.get("PUBLIC_URL") or "").strip().rstrip("/")

        ts_status = await asyncio.to_thread(
            tailscale.check_tailscale_funnel,
            port=port,
            configured_public_url=configured_url,
        )
        check_url = ts_status.public_url or configured_url
        endpoints = await asyncio.to_thread(tailscale.check_endpoints, port, check_url)

        env = config.child_env()
        driver = "ardia" if (env.get("AGY_AT_HOME_DRIVER") or "").strip().lower() == "ardia" else "agent-browser"
        cdp_port = (env.get("AGY_AT_HOME_CDP_PORT") or str(config.CDP_PORT)).strip()
        cdp_code, _ = await asyncio.to_thread(
            tailscale._http_probe,
            f"http://127.0.0.1:{cdp_port}/json/version",
            use_proxy=False,
            timeout=2.0,
        )
        from agy_at_home import bridge as _bridge
        browser_bin = await asyncio.to_thread(_bridge.browser_binary)

        overall_ok = bool(
            ts_status.ok
            and endpoints["local_healthy"]
            and (endpoints["public_healthy"] or endpoints["public_mcp_reachable"])
            and (cdp_code == 200 or bool(browser_bin) or driver == "ardia")
        )
        payload = {
            "ok": overall_ok,
            "tailscale": ts_status.to_dict(),
            "server": {
                "port": port,
                "local_healthy": endpoints["local_healthy"],
                "public_url": check_url,
                "public_healthy": endpoints["public_healthy"],
                "public_mcp_url": endpoints["public_mcp_url"],
                "public_mcp_reachable": endpoints["public_mcp_reachable"],
            },
            "browser": {
                "driver": driver,
                "cdp_port": cdp_port,
                "cdp_running": cdp_code == 200,
                "browser_binary": browser_bin or "",
            },
            "account": (env.get("AGY_AT_HOME_ACCOUNT") or "").strip() or "(browser default)",
            "model_default": config.current_default_model(),
            "connector": (env.get("AGY_AT_HOME_CONNECTOR") or "AGY at Home").strip(),
        }
        return payload, False

    async def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        mid = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        def _ok(result: Any) -> dict[str, Any] | None:
            if mid is None:
                return None
            return {"jsonrpc": "2.0", "id": mid, "result": result}

        def _err(code: int, message: str) -> dict[str, Any] | None:
            if mid is None:
                return None
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}

        if method == "initialize":
            client_proto = params.get("protocolVersion")
            proto = client_proto if isinstance(client_proto, str) and client_proto else PROTOCOL_VERSION
            return _ok({
                "protocolVersion": proto,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "agy-at-home", "version": VERSION},
            })
        if method == "notifications/initialized" or (isinstance(method, str) and method.startswith("notifications/")):
            return None
        if method == "ping":
            return _ok({})
        if method == "tools/list":
            return _ok({"tools": TOOL_DEFINITIONS})
        if method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments")
            if arguments is None:
                arguments = {}
            if not isinstance(arguments, dict):
                return _err(-32602, "arguments must be an object")

            handlers = {
                "web_ai_ask": self.tool_web_ai_ask,
                "web_ai_status": self.tool_web_ai_status,
                "web_ai_cancel": self.tool_web_ai_cancel,
                "web_ai_sessions": self.tool_web_ai_sessions,
                "web_ai_health": self.tool_web_ai_health,
            }
            fn = handlers.get(name)
            if fn is None:
                return _err(-32602, f"unknown tool: {name!r}")
            try:
                payload, is_error = await fn(arguments)
            except Exception as exc:
                _log(f"tool {name} error: {type(exc).__name__}: {exc}")
                payload = {"status": "failed", "error": "internal_error", "message": f"{type(exc).__name__}: {exc}"}
                is_error = True
            return _ok({
                "content": [{"type": "text", "text": json.dumps(payload)}],
                "isError": is_error,
            })

        return _err(-32601, f"method not found: {method}")

    async def send(self, msg: dict[str, Any]) -> None:
        async with self._out_lock:
            sys.stdout.write(json.dumps(msg) + "\n")
            sys.stdout.flush()

    async def shutdown(self) -> None:
        for job in self.jobs.values():
            if job.status == "running":
                runner.cancel(job.session)


async def serve() -> None:
    """Run the MCP JSON-RPC 2.0 server over stdin/stdout."""
    server = HermesMCPServer()
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=64 * 1024 * 1024)
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    tasks: set[asyncio.Task[None]] = set()

    async def _dispatch(msg: dict[str, Any]) -> None:
        resp = await server.handle_message(msg)
        if resp is not None:
            await server.send(resp)

    try:
        while True:
            line = await reader.readline()
            if not line:
                break
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if not isinstance(msg, dict) or "method" not in msg:
                continue
            t = asyncio.create_task(_dispatch(msg))
            tasks.add(t)
            t.add_done_callback(tasks.discard)
    finally:
        await server.shutdown()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
