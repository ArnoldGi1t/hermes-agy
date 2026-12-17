#!/usr/bin/python3 -I
"""neon-acp: an ACP (Agent Client Protocol) agent that fronts the Gemini web app (Neon model).

An ACP client (T3 Code, Zed, ...) starts this over stdio. Each prompt runs fatypc's `ask-gemini`
against the session's cwd; progress lines become thought chunks, Gemini's MCP tool calls
(tailed from fatypc's activity log) become tool-call rows, and the answer becomes the reply.
See https://github.com/Wizhill05/fatypc.

Each prompt opens a fresh one-shot Gemini chat and closes its Chrome tab when the turn ends.
Follow-ups get pointers to the session's earlier question/answer files for context. With
NEON_ACP_WINDOW > 0 the old behaviour returns: the chat stays open and takes follow-ups for that
many minutes. session/cancel kills the running ask-gemini.
"""
import asyncio
import json
import os
import re
import shutil
import signal
import sys
import subprocess
import urllib.error
import urllib.request
import uuid
import hashlib
from pathlib import Path

VERSION = "0.2.0"
DOCS = "https://github.com/Wizhill05/neon-acp/blob/main/docs/setup.md"
CONFIG = Path(os.environ.get("NEON_ACP_CONFIG")
              or Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "neon-acp/config")


def read_env_file(path: Path) -> dict[str, str]:
    """KEY=VALUE lines, shell style: '#' comments, an optional 'export ', optional quotes, ~ and $VARS."""
    out: dict[str, str] = {}
    try:
        text = Path(path).expanduser().read_text()
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("export "):
            line = line[7:].lstrip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = (x.strip() for x in line.split("=", 1))
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k):
            out[k] = os.path.expandvars(":".join(os.path.expanduser(x) for x in v.split(":")))
    return out


# The config file fills in whatever the environment doesn't set, and everything in it (the GEMINI_*
# bridge settings too) is passed on to ask-gemini, so no wrapper script is needed. NEON_ACP_PATH is
# put in front of PATH: ACP clients started from a desktop launcher often have a PATH that can't
# find ask-gemini or agent-browser.
for _k, _v in read_env_file(CONFIG).items():
    os.environ.setdefault(_k, _v)
if os.environ.get("NEON_ACP_PATH"):
    os.environ["PATH"] = os.environ["NEON_ACP_PATH"] + os.pathsep + os.environ.get("PATH", "")

ASK = os.environ.get("NEON_ACP_ASK") or shutil.which("ask-gemini") or "/usr/local/bin/ask-gemini"
TIMEOUT = os.environ.get("NEON_ACP_TIMEOUT", "3600")
WINDOW = os.environ.get("NEON_ACP_WINDOW", "0")
BROWSER = (os.environ.get("NEON_ACP_BROWSER") or os.environ.get("GEMINI_AGENT_BROWSER") or "agent-browser").split()
CDP_PORT = os.environ.get("NEON_ACP_CDP_PORT") or os.environ.get("GEMINI_CDP_PORT") or "9226"
STATE_DIR = Path(os.environ.get("NEON_ACP_STATE", str(Path.home() / ".cache/neon-acp")))
SESS_DIR = STATE_DIR / "sessions"
ACTIVE_DIR = Path(os.environ.get("NEON_ACP_ACTIVE", str(Path.home() / ".cache/neon-acp/active")))


def fatypc_install() -> dict:
    """Locate the fatypc server through its systemd user unit: checkout folder, env file, settings.

    NEON_ACP_FATYPC_UNIT names the unit (default fatypc); NEON_ACP_FATYPC_DIR overrides the folder.
    """
    unit = os.environ.get("NEON_ACP_FATYPC_UNIT", "fatypc")
    info = {"unit": unit, "unit_found": False, "dir": None, "env_file": None}
    try:
        r = subprocess.run(["systemctl", "--user", "show", unit, "-p", "LoadState",
                            "-p", "WorkingDirectory", "-p", "EnvironmentFiles"],
                           capture_output=True, text=True, timeout=5)
        props = dict(line.split("=", 1) for line in r.stdout.splitlines() if "=" in line)
        if props.get("LoadState") == "loaded":
            info["unit_found"] = True
            info["dir"] = props.get("WorkingDirectory") or None
            if props.get("EnvironmentFiles"):
                info["env_file"] = props["EnvironmentFiles"].split()[0]
    except (OSError, subprocess.SubprocessError):
        pass
    if os.environ.get("NEON_ACP_FATYPC_DIR"):
        info["dir"] = os.path.expanduser(os.environ["NEON_ACP_FATYPC_DIR"])
    info["dir"] = info["dir"] or str(Path.home() / "fatypc")
    conf = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    info["env_file"] = info["env_file"] or str(conf / "fatypc/env")
    info["env"] = read_env_file(Path(info["env_file"]))
    return info


_activity: Path | None = None


def activity_path() -> Path:
    """fatypc's activity log: $NEON_ACP_ACTIVITY, else <fatypc's STATE_DIR>/activity.jsonl."""
    global _activity
    if _activity is None:
        if os.environ.get("NEON_ACP_ACTIVITY"):
            _activity = Path(os.path.expanduser(os.environ["NEON_ACP_ACTIVITY"]))
        else:
            f = fatypc_install()
            # STATE_DIR defaults to <checkout>/state; an absolute STATE_DIR wins the join.
            _activity = Path(f["dir"]) / (f["env"].get("STATE_DIR") or "state") / "activity.jsonl"
    return _activity
MODELS = [
    {"modelId": "neon", "name": "Gemini Neon (Deeper analysis)"},
    {"modelId": "hydrogen", "name": "Gemini Hydrogen (Fast)"},
    {"modelId": "auto", "name": "Gemini (current UI selection)"},
]
EXIT_HINTS = {
    1: "timeout, browser or account error",
    3: "Gemini had no tools after a retry (tool quota is probably used up)",
    4: "no live session (--inbox-only)",
}
KIND = {"read_file": "read", "list_files": "search", "search": "search", "write_file": "edit",
        "edit_file": "edit", "run_command": "execute", "start_background": "execute",
        "stop_background": "other"}

out_lock = asyncio.Lock()
sessions: dict[str, dict] = {}
SAVED = ("cwd", "model", "started", "chat", "qids")
HISTORY_KEEP = 6


def debug(msg: str) -> None:
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        with open(STATE_DIR / "proxy.log", "a") as f:
            f.write(f"{__import__('time').strftime('%F %T')} [{os.getpid()}] {msg}\n")
    except OSError:
        pass


def valid_sid(sid) -> bool:
    """Session ids become file names under SESS_DIR; refuse anything that could leave it."""
    return isinstance(sid, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", sid) is not None


def save_session(sid: str) -> None:
    SESS_DIR.mkdir(parents=True, exist_ok=True)
    (SESS_DIR / f"{sid}.json").write_text(json.dumps({k: sessions[sid].get(k) for k in SAVED}))


def restore_session(sid: str, cwd: str | None) -> dict:
    """T3 spawns a fresh proxy per turn, so session state lives on disk."""
    try:
        data = json.loads((SESS_DIR / f"{sid}.json").read_text())
    except (OSError, ValueError):
        data = {"cwd": cwd, "model": "neon", "started": True}  # loaded => it ran before
    data.update(proc=None, cancelled=False)
    if cwd:
        data["cwd"] = cwd
    data["cwd"] = data.get("cwd") or os.getcwd()
    sessions[sid] = data
    return data


async def send(msg: dict) -> None:
    async with out_lock:
        sys.stdout.write(json.dumps(msg) + "\n")
        sys.stdout.flush()


async def notify(sid: str, update: dict) -> None:
    await send({"jsonrpc": "2.0", "method": "session/update",
                "params": {"sessionId": sid, "update": update}})


async def text_update(sid: str, kind: str, text: str) -> None:
    await notify(sid, {"sessionUpdate": kind, "content": {"type": "text", "text": text}})


def prompt_text(blocks: list) -> str:
    parts = []
    for b in blocks or []:
        t = b.get("type")
        if t == "text":
            parts.append(b.get("text", ""))
        elif t == "resource":
            r = b.get("resource", {})
            if "text" in r:
                parts.append(f"<file uri=\"{r.get('uri', '')}\">\n{r['text']}\n</file>")
            else:
                parts.append(f"(attached: {r.get('uri', '')})")
        elif t == "resource_link":
            parts.append(f"(see {b.get('uri', '')})")
    text = "\n\n".join(p for p in parts if p)
    # T3 prepends its own harness rules (interaction mode, browser/preview tools) that mean
    # nothing to Gemini; keep only the user's request.
    return re.sub(r"<t3_code_instructions>.*?</t3_code_instructions>\s*", "", text, flags=re.S).strip()


SCOPE_NOTE = ("(Follow this question's own instructions about changing files; they replace any "
              "earlier question's limits in this session.)\n\n")


def history_note(s: dict) -> str:
    qids = (s.get("qids") or [])[-HISTORY_KEEP:]
    if not qids:
        return ""
    d = Path(s["cwd"]) / ".gemini"
    files = ", ".join(f"{d}/questions/{q}.md + {d}/answers/{q}.md" for q in qids)
    return ("(This is a follow-up in an ongoing conversation. Earlier questions and your answers, "
            f"oldest first: {files}. Read the ones you need for context with read_file before answering.)\n\n")


def close_tab(s: dict) -> None:
    """Close the Gemini tab this turn opened (one-shot mode), so tabs don't pile up in Chrome."""
    env = {k: v for k, v in os.environ.items() if k.lower() not in ("http_proxy", "https_proxy", "all_proxy")}
    m = re.search(r"/app/([0-9a-f]+)", s.get("chat") or "")
    if m:
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            base = f"http://127.0.0.1:{CDP_PORT}/json"
            tabs = json.load(opener.open(f"{base}/list", timeout=3))
            hits = [t for t in tabs if t.get("type") == "page" and f"/app/{m.group(1)}" in t.get("url", "")]
            for t in hits:
                opener.open(f"{base}/close/{t['id']}", timeout=3).read()
            if hits:
                debug(f"closed {len(hits)} tab(s) for {m.group(0)}")
                return
        except (OSError, ValueError) as e:
            debug(f"close tab via CDP: {e}")
    # No chat id yet (failed or cancelled early): close ask-gemini's pinned tab for this folder.
    session = "gb-" + hashlib.sha1(str(Path(s["cwd"]).resolve()).encode()).hexdigest()[:8]
    try:
        subprocess.run([*BROWSER, "--session", session, "--cdp", CDP_PORT, "--pin-tab", "tab", "close"],
                       capture_output=True, timeout=30, cwd="/tmp", env=env)
        debug(f"closed pinned tab of {session}")
    except (OSError, subprocess.SubprocessError) as e:
        debug(f"close tab via agent-browser: {e}")


def tool_title(rec: dict) -> tuple[str, list]:
    tool, a = rec.get("tool", "?"), rec.get("args") or {}
    path = a.get("path") or a.get("cwd")
    if tool == "run_command":
        return f"$ {a.get('command', '')[:200]}", []
    if tool == "start_background":
        return f"start {a.get('name', '')}: {a.get('command', '')[:160]}", []
    if tool == "stop_background":
        return f"stop {a.get('name', '')}", []
    if tool == "search":
        return f"search {a.get('pattern', '')!r} in {a.get('path', '.')}", []
    locs = [{"path": path}] if path and str(path).startswith("/") else []
    return f"{tool} {path or ''}".strip(), locs


def tool_content(rec: dict) -> list:
    a = rec.get("args") or {}
    if rec.get("tool") == "edit_file" and a.get("path"):
        return [{"type": "diff", "path": a["path"], "oldText": a.get("old_string", ""),
                 "newText": a.get("new_string", "")}]
    if rec.get("tool") == "write_file" and a.get("path"):
        return [{"type": "diff", "path": a["path"], "oldText": None, "newText": a.get("content", "")}]
    return []


ABS_PATH = re.compile(r"(?<![\w.~-])(/[\w.@+-]+(?:/[\w.@+-]+)*)")


def evidence_paths(rec: dict) -> list[str]:
    """Absolute paths a tool call touches: path/cwd args plus absolute paths in a command."""
    a = rec.get("args") or {}
    out = [v for k in ("path", "cwd") if isinstance(v := a.get(k), str) and v.startswith("/")]
    if isinstance(a.get("command"), str):
        out += ABS_PATH.findall(a["command"])
    return [os.path.normpath(x) for x in out]


def under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def active_runs() -> dict[str, str]:
    """run key -> cwd for every live neon-acp prompt on this machine (stale entries dropped)."""
    runs = {}
    for f in ACTIVE_DIR.glob("*"):
        try:
            pid = int(f.name.split("-", 1)[0])
            os.kill(pid, 0)
            runs[f.name] = os.path.normpath(f.read_text())
        except (ValueError, ProcessLookupError, PermissionError, OSError):
            f.unlink(missing_ok=True)
    return runs


def belongs_to(rec: dict, me: str, my_cwd: str) -> bool:
    """Attribute a fatypc tool call to one of the concurrently running Neon sessions."""
    runs = active_runs()
    runs.setdefault(me, os.path.normpath(my_cwd))
    paths = evidence_paths(rec)
    best, best_len = None, -1
    for path in paths:
        for key, cwd in runs.items():
            if under(path, cwd) and len(cwd) > best_len:
                best, best_len = key, len(cwd)
    if best is not None:
        return best == me
    return len(runs) == 1  # no usable path evidence: show only if we're the only run


def is_plumbing(rec: dict) -> bool:
    # Gemini's own inbox polling/answering; not interesting to show.
    return "gemini-inbox" in str((rec.get("args") or {}).get("command", ""))


async def tail_activity(sid: str, start: int, stop: asyncio.Event) -> None:
    pos, shown = start, set()
    me, cwd = sessions[sid]["run_key"], sessions[sid]["cwd"]
    while True:
        try:
            size = activity_path().stat().st_size
            if size < pos:  # rotated
                pos = 0
            if size > pos:
                with open(activity_path(), "rb") as f:
                    f.seek(pos)
                    chunk = f.read()
                cut = chunk.rfind(b"\n") + 1
                pos += cut
                for line in chunk[:cut].splitlines():
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if rec.get("phase") == "start" and not belongs_to(rec, me, cwd):
                        continue
                    await relay_tool(sid, rec, shown)
        except FileNotFoundError:
            pass
        if stop.is_set():
            return
        try:
            await asyncio.wait_for(stop.wait(), 0.7)
        except asyncio.TimeoutError:
            pass


async def relay_tool(sid: str, rec: dict, shown: set) -> None:
    """Relay one activity record; an end is shown only if its start was (ours, not plumbing)."""
    cid = f"neon-{rec.get('id')}"
    if rec.get("phase") == "start":
        if is_plumbing(rec):
            return
        shown.add(cid)
        title, locs = tool_title(rec)
        await notify(sid, {"sessionUpdate": "tool_call", "toolCallId": cid, "title": title,
                           "kind": KIND.get(rec.get("tool"), "other"), "status": "in_progress",
                           "locations": locs, "content": tool_content(rec),
                           "rawInput": rec.get("args")})
    elif rec.get("phase") == "end" and cid in shown:
        preview = rec.get("preview") or ""
        content = [{"type": "content", "content": {"type": "text", "text": preview}}] if preview else []
        await notify(sid, {"sessionUpdate": "tool_call_update", "toolCallId": cid,
                           "status": "completed" if rec.get("ok") else "failed",
                           **({"content": content} if rec.get("tool") not in ("edit_file", "write_file") else {}),
                           "rawOutput": {"preview": preview}})


async def run_prompt(sid: str, text: str) -> str:
    s = sessions[sid]
    argv = [ASK, "-C", s["cwd"], "--model", s["model"], "--task", "--window", WINDOW,
            "--timeout", TIMEOUT]
    if not s["started"] or WINDOW == "0":
        argv.append("--new")
    try:
        start = activity_path().stat().st_size
    except FileNotFoundError:
        start = 0
    s["run_key"] = f"{os.getpid()}-{sid}"
    ACTIVE_DIR.mkdir(parents=True, exist_ok=True)
    marker = ACTIVE_DIR / s["run_key"]
    marker.write_text(s["cwd"])
    try:
        return await _run(sid, s, argv, start, text)
    finally:
        marker.unlink(missing_ok=True)


async def _run(sid: str, s: dict, argv: list, start: int, text: str) -> str:
    proc = await asyncio.create_subprocess_exec(
        *argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, start_new_session=True, cwd=s["cwd"])
    s["proc"], s["cancelled"] = proc, False
    stop = asyncio.Event()
    tailer = asyncio.create_task(tail_activity(sid, start, stop))
    s["chat"] = None if WINDOW == "0" else s.get("chat")
    lead = (SCOPE_NOTE + (history_note(s) if WINDOW == "0" else "")) if s["started"] else ""
    proc.stdin.write((lead + text).encode())
    await proc.stdin.drain()
    proc.stdin.close()

    err_tail: list[str] = []
    run_qids: list[str] = []

    async def pump_err():
        async for raw in proc.stderr:
            line = raw.decode(errors="replace").rstrip()
            if not line:
                continue
            err_tail.append(line)
            del err_tail[:-15]
            m = re.search(r"chat: (\S+)|open Gemini session \((\S+)\)", line)
            if m and "/app/" in (m.group(1) or m.group(2)):
                s["chat"] = m.group(1) or m.group(2)
            q = re.search(r"\] (q\d+): ", line)
            if q and q.group(1) not in run_qids:
                run_qids.append(q.group(1))
            await text_update(sid, "agent_thought_chunk", line + "\n")

    err_task = asyncio.create_task(pump_err())
    answer = (await proc.stdout.read()).decode(errors="replace")
    await err_task
    code = await proc.wait()
    await asyncio.sleep(1.0)  # let the last tool-call lines land
    stop.set()
    await tailer
    s["proc"] = None
    if WINDOW == "0":
        await asyncio.to_thread(close_tab, s)

    if s["cancelled"]:
        return "cancelled"
    if code == 0:
        s["started"] = True
        s["qids"] = ((s.get("qids") or []) + run_qids[-1:])[-HISTORY_KEEP:]
        save_session(sid)
        body = answer.strip() or "(Gemini returned an empty answer.)"
        if s.get("chat"):
            body += f"\n\n---\nGemini chat: {s['chat']}"
        await text_update(sid, "agent_message_chunk", body)
    else:
        hint = EXIT_HINTS.get(code, "error")
        await text_update(sid, "agent_message_chunk",
                          f"ask-gemini failed (exit {code}: {hint}). Run `neon-acp doctor` in a terminal to check the setup.\n\n```\n" + "\n".join(err_tail) + "\n```"
                          + (f"\n\n{answer.strip()}" if answer.strip() else ""))
    return "end_turn"


async def handle(msg: dict) -> None:
    mid, method, p = msg.get("id"), msg.get("method"), msg.get("params") or {}
    debug(f"<- {method} {json.dumps({k: v for k, v in p.items() if k != 'prompt'})[:300]}")

    async def reply(result=None, error=None):
        if mid is None:
            return
        await send({"jsonrpc": "2.0", "id": mid, **({"error": error} if error else {"result": result})})

    try:
        if "sessionId" in p and not valid_sid(p["sessionId"]):
            return await reply(error={"code": -32602, "message": "invalid sessionId"})
        if method == "initialize":
            await reply({"protocolVersion": 1,
                         "agentCapabilities": {"loadSession": True,
                                               "promptCapabilities": {"image": False, "audio": False,
                                                                      "embeddedContext": True}},
                         "authMethods": [],
                         "agentInfo": {"name": "gemini-neon", "title": "Gemini Neon", "version": VERSION}})
        elif method == "authenticate":
            await reply({})
        elif method == "session/new":
            sid = "neon-" + uuid.uuid4().hex[:12]
            sessions[sid] = {"cwd": p.get("cwd") or os.getcwd(), "model": "neon", "started": False,
                             "proc": None, "cancelled": False}
            save_session(sid)
            await reply({"sessionId": sid,
                         "models": {"currentModelId": "neon", "availableModels": MODELS}})
        elif method in ("session/load", "session/resume", "unstable_resumeSession"):
            s = restore_session(p.get("sessionId"), p.get("cwd"))
            await reply({"models": {"currentModelId": s["model"], "availableModels": MODELS}})
        elif method == "session/set_model":
            s = sessions.get(p.get("sessionId"))
            if not s:
                return await reply(error={"code": -32602, "message": "unknown session"})
            if p.get("modelId") not in {m["modelId"] for m in MODELS}:
                return await reply(error={"code": -32602, "message": f"unknown model {p.get('modelId')}"})
            s["model"] = p["modelId"]
            save_session(p["sessionId"])
            await reply({})
        elif method == "session/prompt":
            sid = p.get("sessionId")
            s = sessions.get(sid) or (restore_session(sid, None) if (SESS_DIR / f"{sid}.json").exists() else None)
            if not s:
                return await reply(error={"code": -32602, "message": "unknown session"})
            if s.get("proc"):
                return await reply(error={"code": -32000, "message": "a Gemini task is already running in this session"})
            text = prompt_text(p.get("prompt"))
            if not text.strip():
                return await reply({"stopReason": "end_turn"})
            await reply({"stopReason": await run_prompt(sid, text)})
        elif method == "session/cancel":
            s = sessions.get(p.get("sessionId"))
            if s and s.get("proc") and s["proc"].returncode is None:
                s["cancelled"] = True
                try:
                    os.killpg(s["proc"].pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
        elif mid is not None:
            await reply(error={"code": -32601, "message": f"method not found: {method}"})
    except Exception as e:  # keep the agent alive
        await reply(error={"code": -32603, "message": f"{type(e).__name__}: {e}"})


# ---------------------------------------------------------------- setup check and client config


class Report:
    """Collects doctor results; prints one line per check, with a fix under each problem."""

    def __init__(self) -> None:
        self.fails = self.warns = 0
        color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
        self.tags = {k: (f"\033[{c}m{t}\033[0m" if color else t) for k, (c, t) in
                     {"ok": ("32", "  ok  "), "warn": ("33", " warn "), "fail": ("31", " FAIL "),
                      "info": ("2", "  --  ")}.items()}

    def section(self, name: str) -> None:
        print(f"\n{name}")

    def line(self, kind: str, msg: str, fix: str = "") -> None:
        self.fails += kind == "fail"
        self.warns += kind == "warn"
        print(f"  [{self.tags[kind]}] {msg}")
        for i, part in enumerate(fix.splitlines()):
            print(f"           {'fix: ' if i == 0 else '     '}{part}")


def _get(url: str, proxy: bool = False, timeout: float = 5) -> tuple[int, str]:
    opener = urllib.request.build_opener(*([] if proxy else [urllib.request.ProxyHandler({})]))
    try:
        with opener.open(url, timeout=timeout) as r:
            return r.status, r.read(2000).decode(errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, ""
    except (OSError, ValueError) as e:
        return 0, str(getattr(e, "reason", e))


def _self_path() -> str:
    return os.path.realpath(sys.argv[0])


def chrome_binary() -> str | None:
    """The browser ask-gemini starts when nothing answers on the debugging port (same lookup order)."""
    if os.environ.get("GEMINI_CHROME"):
        return shutil.which(os.environ["GEMINI_CHROME"]) or os.environ["GEMINI_CHROME"]
    return next((p for n in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")
                 if (p := shutil.which(n))), None)


def doctor(live: bool = False) -> int:
    r = Report()
    print(f"neon-acp {VERSION} setup check   (guide: {DOCS})")

    r.section("neon-acp")
    r.line("ok", f"python {sys.version.split()[0]}, running {_self_path()}")
    if CONFIG.exists():
        r.line("ok", f"config file {CONFIG}")
    else:
        r.line("info", f"no config file at {CONFIG} (optional; install.sh creates one from config.example)")
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        r.line("ok", f"state folder {STATE_DIR}")
    except OSError as e:
        r.line("fail", f"can't create the state folder {STATE_DIR}: {e}", "set NEON_ACP_STATE to a writable folder")

    r.section("fatypc server (Gemini's hands on this machine)")
    f = fatypc_install()
    env = f["env"]
    port = env.get("PORT", "8791")
    code, body = _get(f"http://127.0.0.1:{port}/health")
    healthy = code == 200
    if f["unit_found"]:
        state = subprocess.run(["systemctl", "--user", "is-active", f["unit"]], capture_output=True, text=True).stdout.strip()
        if state == "active":
            r.line("ok", f"{f['unit']}.service is running from {f['dir']}")
        else:
            r.line("fail", f"{f['unit']}.service is {state or 'not running'}",
                   f"systemctl --user restart {f['unit']}; journalctl --user -u {f['unit']} -n 50")
    elif healthy:
        r.line("warn", f"a server answers on port {port}, but there's no {f['unit']}.service unit to find its folder",
               "set NEON_ACP_FATYPC_UNIT to its unit name, or NEON_ACP_FATYPC_DIR to its folder, in the config file")
    else:
        r.line("fail", f"fatypc isn't installed (no {f['unit']}.service unit)",
               f"install it: {DOCS}#2-the-fatypc-server\n"
               "running it another way? set NEON_ACP_FATYPC_UNIT (unit name) or NEON_ACP_FATYPC_DIR (its folder)")
    if not env:
        r.line("warn", f"can't read fatypc's settings file {f['env_file']}",
               "fatypc's install.sh writes it; without it neon-acp assumes port 8791 and <folder>/state")
    if healthy:
        r.line("ok", f"answers on http://127.0.0.1:{port}/health")
    else:
        r.line("fail", f"nothing answers on http://127.0.0.1:{port}/health ({code or body})",
               "start the server (see above) and check PORT in its settings file")
    url = env.get("PUBLIC_URL", "").rstrip("/")
    if not url:
        r.line("warn", "PUBLIC_URL isn't set in fatypc's settings, so the public URL wasn't checked")
    else:
        code, body = _get(f"{url}/health", proxy=True, timeout=10)
        if code == 200:
            r.line("ok", f"public URL {url} reaches it (the Gemini connector URL is {url}/mcp)")
        else:
            r.line("warn", f"{url}/health didn't answer from here ({code or body})",
                   "Gemini connects from Google's servers, so this URL must work from the internet.\n"
                   f"check your tunnel: {DOCS}#public-url")
    if env.get("ACCESS") != "full" and env.get("WORKSPACE"):
        r.line("warn", f"sandboxed mode: Gemini only sees {env['WORKSPACE']}",
               "open Neon threads in folders under it; neon-acp is mostly tested with ACCESS=full")
    inbox = shutil.which("gemini-inbox", path=env["PATH"]) if env.get("PATH") else shutil.which("gemini-inbox")
    if inbox:
        r.line("ok", f"gemini-inbox is on the PATH fatypc gives Gemini ({inbox})" if env.get("PATH") else
               f"gemini-inbox is on your PATH ({inbox}); fatypc's own PATH couldn't be read")
    else:
        r.line("fail", "gemini-inbox isn't on the PATH fatypc gives Gemini's commands",
               f"install the bridge (step 4 of the guide), or add its folder to PATH= in {f['env_file']}\n"
               f"and run: systemctl --user restart {f['unit']}")
    log = activity_path()
    server_py = Path(f["dir"]) / "server.py"
    try:
        patched = "activity.jsonl" in server_py.read_text()
    except OSError:
        patched = None
    if patched:
        r.line("ok", "activity log is on (tool calls will show as rows)")
    elif patched is None:
        r.line("warn", f"can't read {server_py} to check the activity-log patch",
               "set NEON_ACP_FATYPC_DIR to the fatypc folder, or NEON_ACP_ACTIVITY to the log file")
    else:
        r.line("warn", "fatypc doesn't write an activity log, so threads show no tool rows",
               f"cd {f['dir']} && git apply {Path(_self_path()).parent}/fatypc-activity-log.patch"
               f" && systemctl --user restart {f['unit']}\n(the patch file is in the neon-acp repo)")
    if log.exists():
        r.line("ok", f"activity log {log}")
    elif patched:
        r.line("info", f"activity log {log} appears after Gemini's first tool call")

    r.section("Bridge (drives the Gemini web app)")
    ask = shutil.which(ASK) or (ASK if os.access(ASK, os.X_OK) else None)
    if not ask:
        r.line("fail", f"ask-gemini not found ({ASK})",
               f"cd {f['dir']}/bridge && ./install.sh     (or set NEON_ACP_ASK to its path)")
    else:
        try:
            out = subprocess.run([ask, "--help"], capture_output=True, text=True, timeout=30).stdout
        except (OSError, subprocess.SubprocessError) as e:
            out = ""
            r.line("fail", f"{ask} --help failed: {e}")
        if out:
            if "--task" in out and "--window" in out:
                r.line("ok", f"ask-gemini {ask}")
            else:
                r.line("fail", f"{ask} is too old (no --task/--window options)",
                       f"cd {f['dir']} && git pull && (cd bridge && ./install.sh)")
    ab = shutil.which(BROWSER[0])
    if ab:
        ver = subprocess.run([ab, "--version"], capture_output=True, text=True, timeout=30).stdout.strip()
        r.line("ok", f"agent-browser {ver} ({ab})")
    else:
        r.line("fail", f"{BROWSER[0]} not found on PATH",
               "npm install -g agent-browser   (needs Node.js 18+)\n"
               "installed but the ACP client can't see it? add its folder to NEON_ACP_PATH in the config file")
    r.line("info", f"connector name: {os.environ.get('GEMINI_APP_NAME', 'Fatypc')} (GEMINI_APP_NAME; must match Gemini's @ menu)")
    acct = os.environ.get("GEMINI_ACCOUNT")
    r.line("info", f"Google account: {acct}" if acct else
           "Google account: the browser's default (set GEMINI_ACCOUNT if the profile has several)")

    r.section("Browser (a Chromium-based browser ask-gemini controls over CDP)")
    code, body = _get(f"http://127.0.0.1:{CDP_PORT}/json/version", timeout=2)
    if code == 200:
        try:
            name = json.loads(body).get("Browser", "a browser")
        except ValueError:
            name = "a browser"
        r.line("ok", f"{name} is listening on debugging port {CDP_PORT}; ask-gemini will use it")
    else:
        chrome = chrome_binary()
        profile = Path(os.environ.get("GEMINI_CHROME_PROFILE") or Path.home() / ".config/fatypc/chrome-profile")
        if not chrome:
            r.line("fail", "no Chrome or Chromium found, and nothing listens on debugging port " + CDP_PORT,
                   "install Google Chrome or Chromium, or set GEMINI_CHROME to a Chromium-based browser\n"
                   f"(Brave, Edge, Vivaldi). Firefox and Safari don't work. See {DOCS}#3-the-browser")
        else:
            r.line("ok", f"not running yet; ask-gemini will start {chrome} on port {CDP_PORT}")
            if "/snap/" in chrome or os.path.realpath(chrome).endswith("/snap"):
                r.line("warn", "this is the Snap build, which can't use a profile in a hidden folder like ~/.config",
                       "set GEMINI_CHROME_PROFILE to a visible folder (e.g. ~/gemini-chrome) or install the .deb")
            headless = "--headless" in os.environ.get("GEMINI_CHROME_ARGS", "")
            if sys.platform.startswith("linux") and not headless and not (
                    os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY") or os.environ.get("GEMINI_DISPLAY")):
                r.line("fail", "no display for Chrome (DISPLAY, WAYLAND_DISPLAY and GEMINI_DISPLAY are unset)",
                       f"on a server, run a virtual display and set GEMINI_DISPLAY: {DOCS}#headless-server")
            if profile.exists():
                r.line("ok", f"profile {profile} exists (whether it's signed in is checked by: neon-acp doctor --live)")
            else:
                r.line("warn", f"profile {profile} doesn't exist yet, so Chrome isn't signed in to Google",
                       f"sign in once: {DOCS}#sign-in-to-google")
    r.line("info", "this check runs with your terminal's environment; the ACP client's may differ (PATH, DISPLAY)")

    r.section("ACP client")
    me = _self_path()
    t3 = Path.home() / ".t3/userdata/settings.json"
    zed = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "zed/settings.json"
    found = False
    if t3.exists():
        try:
            inst = json.loads(t3.read_text()).get("providerInstances") or {}
        except (OSError, ValueError):
            inst = {}
        hits = [k for k, v in inst.items() if isinstance(v, dict) and (cp := (v.get("config") or {}).get("commandPath"))
                and (os.path.realpath(os.path.expanduser(cp)) == me or "neon-acp" in cp)]
        if hits:
            found = True
            r.line("ok", f"T3 Code provider {', '.join(hits)} runs neon-acp")
        else:
            r.line("warn", "T3 Code is installed but no provider runs neon-acp", "neon-acp config t3")
    if zed.exists():
        if "neon-acp" in zed.read_text(errors="replace"):
            found = True
            r.line("ok", "Zed settings mention neon-acp")
        else:
            r.line("info", "Zed is installed; to use neon-acp there: neon-acp config zed")
    if not found and not t3.exists():
        r.line("info", "register neon-acp with your ACP client: neon-acp config")

    if live:
        r.section("Live test (opens Gemini, asks for one word, closes the tab)")
        live_test(r, ask)

    print()
    if r.fails:
        print(f"{r.fails} problem(s), {r.warns} warning(s). Fix the FAIL lines first, then run neon-acp doctor again.")
    elif r.warns:
        print(f"No blocking problems, {r.warns} warning(s)." + ("" if live else " Next: neon-acp doctor --live"))
    else:
        print("All checks passed." + ("" if live else " Next: neon-acp doctor --live"))
    return 1 if r.fails else 0


def live_test(r: Report, ask: str | None) -> None:
    if not ask:
        r.line("fail", "skipped: ask-gemini not found")
        return
    import tempfile
    with tempfile.TemporaryDirectory(prefix="neon-acp-check-") as d:
        s = {"cwd": d, "chat": None}
        argv = [ask, "-C", d, "--model", "hydrogen", "--new", "--window", "0", "--timeout", "300"]
        print(f"           $ {' '.join(argv)}")
        try:
            p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, cwd=d)
            p.stdin.write("Connectivity test from neon-acp. Don't read or change any files; just hand in the single word OK.")
            p.stdin.close()
            for line in p.stderr:
                print(f"           | {line.rstrip()}")
                m = re.search(r"chat: (\S+)", line)
                if m and "/app/" in m.group(1):
                    s["chat"] = m.group(1)
            answer = p.stdout.read().strip()
            code = p.wait()
        except (OSError, subprocess.SubprocessError) as e:
            r.line("fail", f"couldn't run ask-gemini: {e}")
            return
        finally:
            close_tab(s)
        if code == 0:
            r.line("ok", f"Gemini answered {answer[:60]!r} through the connector" + (f" ({s['chat']})" if s["chat"] else ""))
        else:
            r.line("fail", f"ask-gemini exited {code} ({EXIT_HINTS.get(code, 'error')})",
                   f"read the lines above, then the troubleshooting table: {DOCS}#troubleshooting")


def print_config(client: str) -> int:
    cmd = _self_path()
    t3 = {"gemini-neon": {"driver": "acpRegistry", "displayName": "Gemini Neon", "enabled": True,
                          "config": {"source": "local", "commandPath": cmd, "commandArgs": []}}}
    zed = {"Gemini Neon": {"type": "custom", "command": cmd, "args": [], "env": {}}}
    blocks = {
        "t3": ("T3 Code: add under \"providerInstances\" in ~/.t3/userdata/settings.json, then restart T3 Code", t3),
        "zed": ("Zed: add under \"agent_servers\" in ~/.config/zed/settings.json", zed),
    }
    if client not in (*blocks, "all"):
        print(f"unknown client {client!r}; choose t3, zed or all", file=sys.stderr)
        return 2
    for name, (title, obj) in blocks.items():
        if client in (name, "all"):
            body = json.dumps(obj, indent=2)
            print(f"{title}:\n\n{body[2:-2]}\n")   # the entry itself, ready to paste inside the object
    if client == "all":
        print(f"Any other ACP client: run {cmd} with no arguments over stdio.")
    return 0


USAGE = f"""neon-acp {VERSION}: run the Gemini web app as an ACP agent (via fatypc's ask-gemini).

  neon-acp                 speak ACP over stdin/stdout (what your ACP client runs)
  neon-acp doctor          check every part of the setup and say how to fix what's missing
  neon-acp doctor --live   ...and send Gemini a one-word test question
  neon-acp config [t3|zed] print the snippet that registers neon-acp with your client

Settings: {CONFIG} (KEY=VALUE lines; see config.example). Guide: {DOCS}
"""


def cli(argv: list[str]) -> int:
    cmd = argv[0] if argv else ""
    if cmd in ("", "acp", "--acp"):
        if sys.stdin.isatty():
            print(USAGE + "\n(neon-acp waits for an ACP client on stdin; press Ctrl-C to quit.)", file=sys.stderr)
        asyncio.run(main())
        return 0
    if cmd == "doctor":
        return doctor(live="--live" in argv[1:])
    if cmd == "config":
        return print_config(argv[1] if len(argv) > 1 else "all")
    if cmd in ("-V", "--version", "version"):
        print(f"neon-acp {VERSION}")
        return 0
    print(USAGE, file=sys.stdout if cmd in ("-h", "--help", "help") else sys.stderr)
    return 0 if cmd in ("-h", "--help", "help") else 2


async def main() -> None:
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=64 * 1024 * 1024)
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    tasks = set()
    while True:
        line = await reader.readline()
        if not line:
            break
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if "method" not in msg:
            continue  # responses to requests we never send
        t = asyncio.create_task(handle(msg))
        tasks.add(t)
        t.add_done_callback(tasks.discard)
    for s in sessions.values():
        if s.get("proc") and s["proc"].returncode is None:
            os.killpg(s["proc"].pid, signal.SIGTERM)


if __name__ == "__main__":
    sys.exit(cli(sys.argv[1:]))
