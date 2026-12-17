"""Command-line entry point for `agy-at-home`."""

import argparse
import asyncio
import hashlib
import json
import os
import signal
import stat
import subprocess
import sys
import uuid
from pathlib import Path

from agy_at_home import VERSION, acp, config, doctor, runner, setup, uninstall

USAGE = f"""agy-at-home {VERSION}: run the Gemini web app as an ACP agent or from the terminal.

  agy-at-home setup [options]                    guided, resumable setup from fresh install to working connector
  agy-at-home ask [options] [QUESTION...]        ask a question about a folder (answer on stdout)
  agy-at-home acp                                speak ACP over stdin/stdout (default on non-tty stdin)
  agy-at-home doctor [--live]                    check every part of the setup
  agy-at-home config [t3|zed|all]                print the snippet that registers agy-at-home with a client
  agy-at-home config set|get|list [...]          read or update AGY_AT_HOME_* settings in the config file
  agy-at-home server <cmd>                       control the MCP server (status|start|stop|restart|logs|passphrase)
  agy-at-home bridge [bridge flags]              run the bridge directly
  agy-at-home uninstall [--yes] [--keep-config]  remove AGY at Home from this machine
  agy-at-home --version | --help

Settings: {config.CONFIG} (KEY=VALUE lines; see config.example). Guide: {config.DOCS}
"""


def _self_path() -> str:
    return os.path.realpath(sys.argv[0])


def _format_tool_start(rec: dict) -> str:
    tool, a = rec.get("tool", "?"), rec.get("args") or {}
    if tool == "read_file":
        return f"  read  {a.get('path', '')}"
    if tool == "list_files":
        return f"  list  {a.get('path', '.')}"
    if tool == "search":
        return f"  search  {a.get('pattern', '')!r} in {a.get('path', '.')}"
    if tool == "write_file":
        return f"  write  {a.get('path', '')}"
    if tool == "edit_file":
        return f"  edit  {a.get('path', '')}"
    if tool == "run_command":
        return f"  $ {a.get('command', '')[:120]}"
    if tool == "start_background":
        return f"  start  {a.get('name', '')}: {a.get('command', '')[:100]}"
    if tool == "stop_background":
        return f"  stop  {a.get('name', '')}"
    target = a.get("path") or a.get("cwd") or ""
    return f"  {tool}  {target}".rstrip()


class TerminalSink(runner.Sink):
    """Writes only the answer to stdout; progress and short tool lines go to stderr."""

    def __init__(self, quiet: bool = False) -> None:
        self.quiet = quiet
        self.exit_code = 0

    async def progress(self, line: str) -> None:
        if not self.quiet:
            print(line, file=sys.stderr, flush=True)

    async def tool_start(self, rec: dict) -> None:
        if not self.quiet:
            print(_format_tool_start(rec), file=sys.stderr, flush=True)

    async def tool_end(self, rec: dict) -> None:
        if not self.quiet:
            status = " ok" if rec.get("ok") else " failed"
            print(f" {status}", file=sys.stderr, flush=True)

    async def answer(self, text: str, chat: str | None) -> None:
        if text:
            sys.stdout.write(text if text.endswith("\n") else text + "\n")
            sys.stdout.flush()
        if chat and not self.quiet:
            print(f"chat: {chat}", file=sys.stderr, flush=True)

    async def failed(self, code: int, hint: str, stderr_tail: list[str], partial: str) -> None:
        self.exit_code = code
        print(f"agy-at-home: bridge failed (exit {code}: {hint})", file=sys.stderr, flush=True)


def _cmd_ask(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="agy-at-home ask", description="Ask a question about a folder.")
    p.add_argument("-C", dest="cwd", default=".", help="project folder (default: current directory)")
    p.add_argument("-m", "--model", choices=config.VALID_MODELS, default=None,
                   help=f"model to use (default: {config.DEFAULT_MODEL}, or the continued session's model)")
    p.add_argument("-c", "--continue", dest="cont", action="store_true",
                   help="continue the last ask session for this folder")
    p.add_argument("--chat", action="store_true", help="turn off Task mode")
    p.add_argument("--window", default=None, help="minutes to keep the chat open (default: config/0)")
    p.add_argument("--timeout", default=None, help="seconds to wait for an answer")
    p.add_argument("--account", default=None, help="Google account email")
    p.add_argument("-q", "--quiet", action="store_true", help="hide progress and tool lines on stderr")
    p.add_argument("question", nargs="*", help="question text (reads from stdin if omitted)")
    try:
        args = p.parse_args(argv)
    except SystemExit as e:
        return int(e.code) if isinstance(e.code, int) else 2

    # Piped input (`git diff | agy-at-home ask "review this"`) is added to the question. Stdin is
    # read only from a pipe or file, so a caller whose stdin is /dev/null or a terminal never blocks.
    piped = None
    if not sys.stdin.isatty():
        mode = os.fstat(0).st_mode
        if stat.S_ISFIFO(mode) or stat.S_ISREG(mode) or not args.question:
            piped = sys.stdin.read()
    if args.question:
        text = " ".join(args.question)
        if piped and piped.strip():
            text += "\n\n<stdin>\n" + piped.rstrip("\n") + "\n</stdin>"
    elif piped is not None:
        text = piped
    else:
        p.print_usage(sys.stderr)
        print("agy-at-home ask: provide a question as arguments or on stdin", file=sys.stderr)
        return 2
    if not text.strip():
        print("agy-at-home ask: empty question", file=sys.stderr)
        return 2

    cwd = str(Path(args.cwd).resolve())
    if not Path(cwd).is_dir():
        print(f"agy-at-home ask: {cwd} is not a folder", file=sys.stderr)
        return 2
    last_key = hashlib.sha1(cwd.encode()).hexdigest()[:16]
    last_file = config.CLI_LAST_DIR / last_key

    session: runner.Session | None = None
    if args.cont and last_file.exists():
        try:
            prev_sid = last_file.read_text().strip()
        except OSError:
            prev_sid = ""
        if runner.valid_sid(prev_sid) and runner.Session.exists(prev_sid):
            session = runner.Session.load(prev_sid, cwd)
    if session is None:
        sid = "agyh-" + uuid.uuid4().hex[:12]
        session = runner.Session(id=sid, cwd=cwd, model=args.model or config.DEFAULT_MODEL, started=False)
    elif args.model is not None:
        session.model = args.model

    session.task = not args.chat
    session.window = args.window
    session.timeout = args.timeout
    session.account = args.account

    sink = TerminalSink(quiet=args.quiet)

    async def _run_with_sigint() -> str:
        loop = asyncio.get_running_loop()
        interrupted = False

        def _on_sigint() -> None:
            nonlocal interrupted
            interrupted = True
            runner.cancel(session)

        try:
            loop.add_signal_handler(signal.SIGINT, _on_sigint)
        except NotImplementedError:
            pass
        try:
            res = await runner.run_turn(session, text, sink)
            return "cancelled" if interrupted else res
        finally:
            try:
                loop.remove_signal_handler(signal.SIGINT)
            except NotImplementedError:
                pass

    try:
        stop_reason = asyncio.run(_run_with_sigint())
    except KeyboardInterrupt:
        runner.cancel(session)
        runner.close_tab(session)
        return 130

    if stop_reason == "cancelled":
        return 130
    if sink.exit_code == 0:
        config.write_private(last_file, session.id)
    return sink.exit_code


def print_config(client: str) -> int:
    cmd = _self_path()
    t3 = {
        "agy-at-home": {
            "driver": "acpRegistry",
            "displayName": "AGY at Home",
            "enabled": True,
            "config": {"source": "local", "commandPath": cmd, "commandArgs": ["acp"]},
        }
    }
    zed = {
        "AGY at Home": {
            "type": "custom",
            "command": cmd,
            "args": ["acp"],
            "env": {},
        }
    }
    blocks = {
        "t3": ('T3 Code: add under "providerInstances" in ~/.t3/userdata/settings.json, then restart T3 Code', t3),
        "zed": ('Zed: add under "agent_servers" in ~/.config/zed/settings.json', zed),
    }
    if client not in (*blocks, "all"):
        print(f"unknown client {client!r}; choose t3, zed or all", file=sys.stderr)
        return 2
    for name, (title, obj) in blocks.items():
        if client in (name, "all"):
            body = json.dumps(obj, indent=2)
            print(f"{title}:\n\n{body[2:-2]}\n")  # the entry itself, ready to paste inside the object
    if client == "all":
        print(f"Any other ACP client: run {cmd} acp over stdio.")
    return 0


def _cmd_config(argv: list[str]) -> int:
    if not argv or argv[0] not in ("set", "get", "list"):
        return print_config(argv[0] if argv else "all")
    sub, rest = argv[0], argv[1:]
    if sub == "set":
        if len(rest) != 2:
            print("usage: agy-at-home config set KEY VALUE", file=sys.stderr)
            return 2
        key, value = rest
        if not config.valid_config_key(key):
            print(f"agy-at-home config: invalid key {key!r} (must match AGY_AT_HOME_*)", file=sys.stderr)
            return 2
        if "\n" in value or "\r" in value:
            print("agy-at-home config: value cannot contain newlines", file=sys.stderr)
            return 2
        config.set_config_value(key, value)
        print(f"{key}={value}")
        return 0
    if sub == "get":
        if len(rest) != 1:
            print("usage: agy-at-home config get KEY", file=sys.stderr)
            return 2
        key = rest[0]
        if not config.valid_config_key(key):
            print(f"agy-at-home config: invalid key {key!r} (must match AGY_AT_HOME_*)", file=sys.stderr)
            return 2
        entries = config.read_env_file(config.CONFIG)
        if key not in entries:
            return 1
        print(entries[key])
        return 0
    if rest:
        print("usage: agy-at-home config list", file=sys.stderr)
        return 2
    entries = config.read_env_file(config.CONFIG)
    for key in sorted(k for k in entries if config.valid_config_key(k)):
        print(f"{key}={entries[key]}")
    return 0


def _cmd_server(argv: list[str]) -> int:
    if not argv:
        print("usage: agy-at-home server status|start|stop|restart|logs|passphrase [NEW]", file=sys.stderr)
        return 2
    sub, rest = argv[0], argv[1:]
    info = config.server_install()
    unit = info["unit"]
    # The tunnel unit (if installed) goes with the server, as in server/run.sh.
    tunnel = unit.removesuffix("-server") + "-tunnel"
    units = [unit] + ([tunnel] if subprocess.run(["systemctl", "--user", "cat", tunnel],
                                                capture_output=True).returncode == 0 else [])
    if sub == "status":
        return subprocess.run(["systemctl", "--user", "status", "--no-pager", *units, *rest]).returncode
    if sub == "start":
        subprocess.run(["systemctl", "--user", "reset-failed", *units], capture_output=True)
        return subprocess.run(["systemctl", "--user", "enable", "--now", *units]).returncode
    if sub == "stop":
        return subprocess.run(["systemctl", "--user", "disable", "--now", *units]).returncode
    if sub == "restart":
        subprocess.run(["systemctl", "--user", "reset-failed", *units], capture_output=True)
        return subprocess.run(["systemctl", "--user", "restart", *units]).returncode
    if sub == "logs":
        args = [a for u in units for a in ("-u", u)]
        return subprocess.run(["journalctl", "--user", *args, "-n", "60", "--no-pager", *rest]).returncode
    if sub == "passphrase":
        state_dir = config.server_state_dir(info)
        pfile = state_dir / "passphrase"
        if rest:
            new_pass = rest[0]
            state_dir.mkdir(parents=True, exist_ok=True)
            fd = os.open(pfile, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            try:
                os.fchmod(fd, 0o600)
                os.write(fd, new_pass.encode("utf-8"))
            finally:
                os.close(fd)
            return subprocess.run(["systemctl", "--user", "restart", unit]).returncode
        try:
            print(pfile.read_text().strip())
            return 0
        except OSError as e:
            print(f"agy-at-home server: can't read {pfile}: {e}", file=sys.stderr)
            return 1
    print(f"unknown server command {sub!r}; choose status, start, stop, restart, logs or passphrase", file=sys.stderr)
    return 2


def _cmd_bridge(argv: list[str]) -> int:
    from agy_at_home import bridge
    return int(bridge.main(argv))


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else list(argv)
    if not args:
        if sys.stdin.isatty():
            print(USAGE)
            return 0
        try:
            asyncio.run(acp.serve())
        except KeyboardInterrupt:
            return 130
        return 0

    cmd, rest = args[0], args[1:]
    if cmd == "setup":
        return setup.main(rest)
    if cmd == "ask":
        return _cmd_ask(rest)
    if cmd in ("acp", "--acp"):
        if sys.stdin.isatty():
            print("(agy-at-home acp waits for an ACP client on stdin; press Ctrl-C to quit.)", file=sys.stderr)
        try:
            asyncio.run(acp.serve())
        except KeyboardInterrupt:
            return 130
        return 0
    if cmd == "doctor":
        return doctor.doctor(live="--live" in rest)
    if cmd == "config":
        return _cmd_config(rest)
    if cmd == "server":
        return _cmd_server(rest)
    if cmd == "bridge":
        return _cmd_bridge(rest)
    if cmd == "uninstall":
        return uninstall.main(rest)
    if cmd in ("-V", "--version", "version"):
        print(f"agy-at-home {VERSION}")
        return 0
    if cmd in ("-h", "--help", "help"):
        print(USAGE)
        return 0
    print(USAGE, file=sys.stderr)
    return 2
