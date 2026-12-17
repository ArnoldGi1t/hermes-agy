"""Guided, resumable terminal setup (`agy-at-home setup`)."""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

from agy_at_home import VERSION, config, doctor

STATE_VERSION = 1
DEFAULT_PORT = 8791
DEFAULT_CONNECTOR = "AGY at Home"
DEFAULT_URL_PREFIX = "https://gemini.google.com"
HEALTH_TIMEOUT_SECONDS = 180   # a brand-new tunnel hostname can take a couple of minutes to resolve
POLL_INTERVAL_SECONDS = 2.0


def _use_color() -> bool:
    return sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def _style(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _use_color() else text


def _bold(text: str) -> str:
    return _style(text, "1")


def _green(text: str) -> str:
    return _style(text, "32")


def _red(text: str) -> str:
    return _style(text, "31")


def _yellow(text: str) -> str:
    return _style(text, "33")


def _dim(text: str) -> str:
    return _style(text, "2")


def ok_line(msg: str) -> None:
    print(f"  {_green('✓')} {msg}")


def fail_line(msg: str, fix: str = "") -> None:
    print(f"  {_red('✗')} {msg}")
    for line in fix.splitlines():
        if line:
            print(f"    {line}")


def warn_line(msg: str) -> None:
    print(f"  {_yellow('!')} {msg}")


def _config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    if base:
        return Path(base).expanduser() / "agy-at-home"
    return Path.home() / ".config" / "agy-at-home"


def config_file_path() -> Path:
    override = os.environ.get("AGY_AT_HOME_CONFIG")
    if override:
        return Path(override).expanduser()
    return _config_dir() / "config"


def setup_state_path() -> Path:
    return _config_dir() / "setup.json"


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def load_state(path: Path | None = None) -> dict[str, Any]:
    target = path or setup_state_path()
    try:
        data = json.loads(target.read_text())
        if isinstance(data, dict) and isinstance(data.get("done"), list) and isinstance(data.get("answers"), dict):
            data.setdefault("version", STATE_VERSION)
            data.setdefault("completed", False)
            return data
    except (OSError, ValueError):
        pass
    return {"version": STATE_VERSION, "done": [], "answers": {}, "completed": False, "updated": _now_iso()}


def save_state(state: dict[str, Any], path: Path | None = None) -> Path:
    target = path or setup_state_path()
    state["version"] = STATE_VERSION
    state["updated"] = _now_iso()
    config.write_private(target, json.dumps(state, indent=2) + "\n")
    return target


def _format_done_range(indices: list[int]) -> str:
    if not indices:
        return ""
    nums = sorted(set(indices))
    if len(nums) == 1:
        return f"step {nums[0]} done"
    ranges: list[str] = []
    start = prev = nums[0]
    for n in nums[1:]:
        if n == prev + 1:
            prev = n
        else:
            ranges.append(f"{start}-{prev}" if start != prev else str(start))
            start = prev = n
    ranges.append(f"{start}-{prev}" if start != prev else str(start))
    return f"steps {', '.join(ranges)} done"


def _render_box(lines: list[str]) -> str:
    width = max((len(line) for line in lines), default=0)
    top = "┌" + "─" * (width + 2) + "┐"
    bot = "└" + "─" * (width + 2) + "┘"
    body = [f"│ {line.ljust(width)} │" for line in lines]
    return "\n".join([top, *body, bot])


@dataclasses.dataclass
class SetupContext:
    state: dict[str, Any]
    state_path: Path
    config_path: Path
    yes: bool = False
    poll_interval: float = POLL_INTERVAL_SECONDS
    health_timeout: float = HEALTH_TIMEOUT_SECONDS
    input_fn: Callable[[str], str] = input
    ran_steps: set = dataclasses.field(default_factory=set)   # steps (re)done in this run

    @property
    def answers(self) -> dict[str, Any]:
        return self.state["answers"]

    def save(self) -> None:
        save_state(self.state, self.state_path)

    def ask(self, prompt: str, default: str = "") -> str:
        raw = self.input_fn(prompt).strip()
        return raw if raw else default

    def confirm(self, prompt: str, default: bool = False, safe_for_yes: bool = True) -> bool:
        if self.yes and safe_for_yes:
            return default
        suffix = "[Y/n]" if default else "[y/N]"
        raw = self.input_fn(f"{prompt} {suffix} ").strip().lower()
        if not raw:
            return default
        return raw in ("y", "yes")

    def wait_enter(self, prompt: str = "Press Enter to continue...") -> None:
        self.input_fn(prompt)


@dataclasses.dataclass
class Step:
    name: str
    title: str
    check: Callable[[SetupContext], tuple[bool, str]]
    run: Callable[[SetupContext], None]


# ---------------------------------------------------------------------------
# Step 1: Requirements
# ---------------------------------------------------------------------------

def _detect_pkg_manager() -> str:
    if shutil.which("apt-get") or shutil.which("apt"):
        return "apt"
    if shutil.which("dnf"):
        return "dnf"
    return "other"


def _check_node() -> tuple[bool, str]:
    node = shutil.which("node")
    if not node:
        return False, "node not found (need Node.js 18+)"
    try:
        out = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"node failed: {e}"
    m = re.match(r"v?(\d+)\.", out)
    if not m or int(m.group(1)) < 18:
        return False, f"node {out or '?'} is too old (need 18+)"
    return True, f"node {out} ({node})"


def _check_uv() -> tuple[bool, str]:
    uv = shutil.which("uv")
    if not uv:
        candidate = Path.home() / ".local" / "bin" / "uv"
        if candidate.is_file() and os.access(candidate, os.X_OK):
            uv = str(candidate)
    if not uv:
        return False, "uv not found"
    try:
        out = subprocess.run([uv, "--version"], capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        out = ""
    return True, f"{out or 'uv'} ({uv})"


def _check_bwrap() -> tuple[bool, str]:
    bw = shutil.which("bwrap")
    if not bw:
        return False, "bubblewrap (bwrap) not found"
    return True, f"bubblewrap ({bw})"


def _check_systemd_user() -> tuple[bool, str]:
    sc = shutil.which("systemctl")
    if not sc:
        return False, "systemctl not found (Linux with systemd is required)"
    try:
        r = subprocess.run([sc, "--user", "show-environment"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"systemd user session check failed: {e}"
    if r.returncode != 0:
        detail = (r.stderr or r.stdout).strip().splitlines()[0] if (r.stderr or r.stdout).strip() else "unavailable"
        return False, f"systemd user session not active ({detail})"
    return True, "systemd user session active"


def _check_agent_browser() -> tuple[bool, str]:
    ab = shutil.which(config.AGENT_BROWSER[0])
    if not ab:
        return False, f"{config.AGENT_BROWSER[0]} not found on PATH"
    try:
        ver = subprocess.run([ab, "--version"], capture_output=True, text=True, timeout=15).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        ver = ""
    return True, f"agent-browser {ver} ({ab})" if ver else f"agent-browser ({ab})"


def _check_browser() -> tuple[bool, str]:
    code, body = doctor._get(f"http://127.0.0.1:{config.CDP_PORT}/json/version", timeout=2)
    if code == 200:
        try:
            name = json.loads(body).get("Browser", "browser")
        except ValueError:
            name = "browser"
        return True, f"{name} listening on CDP port {config.CDP_PORT}"
    binary = doctor._browser_binary()
    if not binary:
        return False, "no Chromium-based browser found (Chrome, Chromium, Brave, Edge, or Vivaldi)"
    return True, f"browser ({binary})"


def _collect_requirements() -> list[tuple[str, bool, str, bool, str]]:
    """Return list of (id, ok, detail, needs_sudo, install_cmd)."""
    pm = _detect_pkg_manager()
    py_ok = sys.version_info >= (3, 10)
    py_ver = sys.version.split()[0]
    py_cmd = "sudo apt install python3" if pm == "apt" else ("sudo dnf install python3" if pm == "dnf" else "install Python 3.10+")

    node_ok, node_msg = _check_node()
    node_cmd = "sudo apt install nodejs npm" if pm == "apt" else ("sudo dnf install nodejs npm" if pm == "dnf" else "install Node.js 18+ and npm")

    ab_ok, ab_msg = _check_agent_browser()
    ab_cmd = "npm i -g agent-browser"

    uv_ok, uv_msg = _check_uv()
    uv_cmd = "curl -LsSf https://astral.sh/uv/install.sh | sh"

    bw_ok, bw_msg = _check_bwrap()
    bw_cmd = "sudo apt install bubblewrap" if pm == "apt" else ("sudo dnf install bubblewrap" if pm == "dnf" else "install bubblewrap via your package manager")

    sd_ok, sd_msg = _check_systemd_user()
    sd_cmd = "ensure you are logged into a Linux systemd user session (XDG_RUNTIME_DIR set)"

    br_ok, br_msg = _check_browser()
    if pm == "apt":
        br_cmd = "sudo apt install chromium   # or install Google Chrome .deb from dl.google.com"
    elif pm == "dnf":
        br_cmd = "sudo dnf install chromium"
    else:
        br_cmd = "install Google Chrome or Chromium (or set AGY_AT_HOME_BROWSER)"

    return [
        ("python", py_ok, f"python {py_ver}" if py_ok else f"python {py_ver} (need 3.10+)", True, py_cmd),
        ("node", node_ok, node_msg, True, node_cmd),
        ("agent-browser", ab_ok, ab_msg, False, ab_cmd),
        ("uv", uv_ok, uv_msg, False, uv_cmd),
        ("bubblewrap", bw_ok, bw_msg, True, bw_cmd),
        ("systemd", sd_ok, sd_msg, True, sd_cmd),
        ("browser", br_ok, br_msg, True, br_cmd),
    ]


def check_requirements(ctx: SetupContext) -> tuple[bool, str]:
    items = _collect_requirements()
    missing = [name for name, ok, *_ in items if not ok]
    if missing:
        return False, f"missing: {', '.join(missing)}"
    return True, "all requirements met"


def run_requirements(ctx: SetupContext) -> None:
    while True:
        items = _collect_requirements()
        missing_nonsudo: list[tuple[str, str]] = []
        missing_sudo: list[tuple[str, str]] = []
        for name, ok, detail, needs_sudo, cmd in items:
            if ok:
                ok_line(detail)
            else:
                fail_line(detail, f"Install: {cmd}")
                if needs_sudo:
                    missing_sudo.append((name, cmd))
                else:
                    missing_nonsudo.append((name, cmd))

        if not missing_nonsudo and not missing_sudo:
            return

        # Offer to run non-sudo installers first (only if prerequisites like node exist for npm).
        node_ready = all(ok for name, ok, *_ in items if name == "node")
        ran_any = False
        for name, cmd in missing_nonsudo:
            if name == "agent-browser" and not node_ready:
                continue
            if ctx.confirm(f"Run `{cmd}` now?", default=False):
                print(f"  Running: {cmd}")
                r = subprocess.run(cmd, shell=True)
                if r.returncode != 0:
                    fail_line(f"`{cmd}` exited {r.returncode}; install it manually and re-check.")
                ran_any = True

        if missing_sudo:
            print()
            print("Install the system packages above (requires sudo), then press Enter to re-check.")
            ctx.wait_enter("Press Enter to re-check (or Ctrl+C to pause)... ")
        elif ran_any:
            print("\nRe-checking requirements...")
        else:
            ctx.wait_enter("Install the missing tools above, then press Enter to re-check... ")


# ---------------------------------------------------------------------------
# Step 2: Access mode
# ---------------------------------------------------------------------------

def check_access(ctx: SetupContext) -> tuple[bool, str]:
    mode = ctx.answers.get("access_mode")
    if mode == "full":
        return True, "full access"
    if mode == "sandbox":
        ws = ctx.answers.get("workspace", "")
        if ws and Path(ws).expanduser().is_dir():
            return True, f"sandbox ({ws})"
        return False, f"sandbox folder missing: {ws}"
    return False, "access mode not chosen"


def run_access(ctx: SetupContext) -> None:
    print("Choose how much of this machine the model can access:")
    print("  1) Full access (default)")
    print("     The model can read/edit files and run commands anywhere your user can")
    print("     (no sudo; ~/.config/agy-at-home and server/ stay hidden). Best on a VM.")
    print("  2) Sandbox folder")
    print("     The model is restricted to one folder only (via bubblewrap).")

    if ctx.yes:
        choice = "1"
    else:
        default_choice = "2" if ctx.answers.get("access_mode") == "sandbox" else "1"
        choice = ctx.ask(f"Choice [{default_choice}]: ", default=default_choice)

    if choice in ("2", "sandbox"):
        while True:
            prev = ctx.answers.get("workspace", "")
            prompt = f"Sandbox folder path [{prev}]: " if prev else "Sandbox folder path: "
            raw = ctx.ask(prompt, default=prev)
            if not raw:
                fail_line("Please enter an existing folder path.")
                continue
            p = Path(raw).expanduser().resolve()
            if not p.is_dir():
                fail_line(f"Folder does not exist: {p}")
                continue
            ctx.answers["access_mode"] = "sandbox"
            ctx.answers["workspace"] = str(p)
            ok_line(f"Sandbox folder: {p}")
            return
    else:
        ctx.answers["access_mode"] = "full"
        ctx.answers["workspace"] = ""
        ok_line("Access mode: full")


# ---------------------------------------------------------------------------
# Step 3: Public URL
# ---------------------------------------------------------------------------

def _current_port(ctx: SetupContext) -> int:
    if ctx.answers.get("port"):
        try:
            return int(ctx.answers["port"])
        except (TypeError, ValueError):
            pass
    info = config.server_install()
    raw = info.get("env", {}).get("PORT")
    if raw:
        try:
            return int(raw)
        except ValueError:
            pass
    return DEFAULT_PORT


def parse_tailscale_status(raw_json: str) -> tuple[bool, str, str]:
    """Parse `tailscale status --json`. Returns (logged_in, dns_name_no_dot, detail)."""
    try:
        data = json.loads(raw_json)
    except ValueError as e:
        return False, "", f"invalid JSON from tailscale: {e}"
    backend = data.get("BackendState", "")
    self_node = data.get("Self") or {}
    dns = (self_node.get("DNSName") or "").rstrip(".")
    if backend != "Running" or not dns:
        return False, "", f"tailscale state is {backend or 'unknown'}"
    return True, dns, f"https://{dns}"


def _setup_tailscale(ctx: SetupContext, port: int) -> str:
    while True:
        ts = shutil.which("tailscale")
        if not ts:
            fail_line("tailscale is not installed", "Install: curl -fsSL https://tailscale.com/install.sh | sh && sudo tailscale up")
            ctx.wait_enter("Press Enter after installing Tailscale (or Ctrl+C to pause)... ")
            continue
        r = subprocess.run([ts, "status", "--json"], capture_output=True, text=True, timeout=15)
        if r.returncode != 0:
            fail_line("tailscale is not running or not logged in", "Run: sudo tailscale up")
            ctx.wait_enter("Press Enter after running `sudo tailscale up`... ")
            continue
        logged_in, dns, url = parse_tailscale_status(r.stdout)
        if not logged_in:
            fail_line(f"tailscale not ready ({url})", "Run: sudo tailscale up")
            ctx.wait_enter("Press Enter after logging in to Tailscale... ")
            continue
        ok_line(f"Tailscale machine: {dns}")

        while True:
            print(f"Running: tailscale funnel --bg {port}")
            print(_dim("  (If Funnel isn't enabled for your tailnet yet, tailscale prints a link: open it and"
                       " approve; this continues by itself.)"))
            # Not captured: tailscale may print an enable link and wait until it's approved.
            fr = subprocess.run([ts, "funnel", "--bg", str(port)])
            if fr.returncode == 0:
                ok_line(f"Tailscale Funnel enabled -> {url}")
                return url
            user = os.environ.get("USER", "$USER")
            fail_line("`tailscale funnel --bg` failed (see its message above).",
                      f"If it says access denied, run: sudo tailscale set --operator={user}")
            ctx.wait_enter("Fix the issue and press Enter to retry... ")


def _setup_cloudflare_named(ctx: SetupContext, port: int) -> tuple[str, str]:
    while not shutil.which("cloudflared"):
        fail_line(
            "cloudflared is not installed",
            "Install from: https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/",
        )
        ctx.wait_enter("Press Enter after installing cloudflared... ")

    print("\nRun these commands (needs a domain on Cloudflare):")
    print("  1. cloudflared tunnel login")
    print("  2. cloudflared tunnel create agy-at-home")
    print("  3. cloudflared tunnel route dns agy-at-home <your-hostname>")
    print()

    cf_dir = Path.home() / ".cloudflared"
    detected_id = ""
    if cf_dir.is_dir():
        creds = sorted(cf_dir.glob("*.json"))
        if creds:
            detected_id = creds[0].stem

    while True:
        prev_host = ctx.answers.get("public_url", "").removeprefix("https://").removeprefix("http://")
        host = ctx.ask(f"Hostname (e.g. mcp.yourdomain.com){f' [{prev_host}]' if prev_host else ''}: ", default=prev_host)
        host = host.removeprefix("https://").removeprefix("http://").rstrip("/").removesuffix("/mcp")
        if host and "." in host and " " not in host:
            break
        fail_line("Enter a valid hostname like mcp.yourdomain.com")

    while True:
        tid_prompt = f"Tunnel ID (from `cloudflared tunnel create`){f' [{detected_id}]' if detected_id else ''}: "
        tid = ctx.ask(tid_prompt, default=detected_id)
        if tid:
            break
        fail_line("Tunnel ID is required.")

    creds_path = cf_dir / f"{tid}.json"
    if not creds_path.is_file():
        warn_line(f"{creds_path} doesn't exist yet: run `cloudflared tunnel create agy-at-home` first, "
                  "or check the tunnel ID.")
    cfg_path = cf_dir / "agy-at-home.yml"
    yml = (
        f"tunnel: {tid}\n"
        f"credentials-file: {creds_path}\n"
        f"ingress:\n"
        f"  - hostname: {host}\n"
        f"    service: http://127.0.0.1:{port}\n"
        f"  - service: http_status:404\n"
    )
    config.write_private(cfg_path, yml)
    url = f"https://{host}"
    ok_line(f"Wrote {cfg_path}")
    return url, str(cfg_path)


def _setup_ngrok(ctx: SetupContext, port: int) -> tuple[str, str]:
    warn_line("Note: the ngrok path is less tested than Tailscale Funnel or Cloudflare.")
    while not shutil.which("ngrok"):
        fail_line("ngrok is not installed", "Install from: https://ngrok.com/download")
        ctx.wait_enter("Press Enter after installing ngrok... ")

    while True:
        r = subprocess.run([shutil.which("ngrok") or "ngrok", "config", "check"], capture_output=True, text=True, timeout=15)
        if r.returncode == 0:
            ok_line("ngrok config looks valid")
            break
        fail_line(
            "ngrok config check failed (missing authtoken?)",
            "Run: ngrok config add-authtoken <your-token>",
        )
        ctx.wait_enter("Press Enter after adding your ngrok authtoken... ")

    while True:
        prev = ctx.answers.get("ngrok_domain", "")
        domain = ctx.ask(f"Your static ngrok domain (e.g. my-app.ngrok-free.app){f' [{prev}]' if prev else ''}: ", default=prev)
        domain = domain.removeprefix("https://").removeprefix("http://").rstrip("/").removesuffix("/mcp")
        if domain and "." in domain and " " not in domain:
            break
        fail_line("Enter a valid domain name.")

    url = f"https://{domain}"
    ok_line(f"ngrok static domain: {url} (will run as agy-at-home-tunnel.service on port {port})")
    return url, domain


def _setup_custom_url(ctx: SetupContext, port: int) -> str:
    print(f"Make sure your reverse proxy forwards HTTPS traffic to http://127.0.0.1:{port}.")
    while True:
        prev = ctx.answers.get("public_url", "")
        raw = ctx.ask(f"Public HTTPS URL (e.g. https://mcp.yourdomain.com){f' [{prev}]' if prev else ''}: ", default=prev)
        url = raw.rstrip("/").removesuffix("/mcp")
        if url.startswith("https://") and len(url) > len("https://"):
            ok_line(f"Using {url}")
            return url
        fail_line("URL must start with https://")


def _setup_cloudflare_quick(ctx: SetupContext, port: int) -> str | None:
    print()
    print(_bold("WARNING: Cloudflare quick tunnel URLs change on every restart."))
    print(_bold("You will have to re-add the connector in Gemini each time. Use for testing only."))
    print()
    if not ctx.confirm("Continue with a temporary quick tunnel?", default=False, safe_for_yes=False):
        return None
    print(f"Start the quick tunnel in another terminal:\n  cloudflared tunnel --url http://127.0.0.1:{port}")
    while True:
        raw = ctx.ask("Paste the https://....trycloudflare.com URL: ")
        url = raw.rstrip("/").removesuffix("/mcp")
        if url.startswith("https://") and len(url) > len("https://"):
            ok_line(f"Using temporary URL {url}")
            return url
        fail_line("URL must start with https://")


def check_public_url(ctx: SetupContext) -> tuple[bool, str]:
    url = ctx.answers.get("public_url", "")
    if not url.startswith("https://"):
        return False, "public URL not configured"
    if ctx.answers.get("tunnel_type") == "cloudflare":
        cfg = ctx.answers.get("tunnel_config", "")
        if not cfg or not Path(cfg).is_file():
            return False, f"cloudflared config missing: {cfg}"
    return True, url


def run_public_url(ctx: SetupContext) -> None:
    port = _current_port(ctx)
    ctx.answers["port"] = port
    while True:
        print(f"Choose how Google's servers will reach this machine (local port {port}):")
        print("  1) Tailscale Funnel (recommended) — free, URL never changes (https://<machine>.<tailnet>.ts.net)")
        print("  2) Cloudflare named tunnel — requires a domain on Cloudflare")
        print("  3) ngrok static domain — free account gives one static domain (less tested)")
        print("  4) My own URL / reverse proxy — you already route an https:// URL here")
        print("  5) Cloudflare quick tunnel — testing only (URL changes on every restart)")

        default_map = {"tailscale": "1", "cloudflare": "2", "ngrok": "3", "custom": "4", "cloudflare_quick": "5"}
        prev_choice = default_map.get(ctx.answers.get("tunnel_type", ""), "1")
        choice = prev_choice if ctx.yes else ctx.ask(f"Choice [{prev_choice}]: ", default=prev_choice)

        if choice == "1":
            url = _setup_tailscale(ctx, port)
            ctx.answers.update({"tunnel_type": "tailscale", "public_url": url, "tunnel_config": "", "ngrok_domain": ""})
            return
        if choice == "2":
            url, cfg_path = _setup_cloudflare_named(ctx, port)
            ctx.answers.update({"tunnel_type": "cloudflare", "public_url": url, "tunnel_config": cfg_path, "ngrok_domain": ""})
            return
        if choice == "3":
            url, domain = _setup_ngrok(ctx, port)
            ctx.answers.update({"tunnel_type": "ngrok", "public_url": url, "tunnel_config": "", "ngrok_domain": domain})
            return
        if choice == "4":
            url = _setup_custom_url(ctx, port)
            ctx.answers.update({"tunnel_type": "custom", "public_url": url, "tunnel_config": "", "ngrok_domain": ""})
            return
        if choice == "5":
            url = _setup_cloudflare_quick(ctx, port)
            if url is not None:
                ctx.answers.update({"tunnel_type": "cloudflare_quick", "public_url": url, "tunnel_config": "", "ngrok_domain": ""})
                return
        else:
            fail_line("Please choose 1, 2, 3, 4, or 5.")


# ---------------------------------------------------------------------------
# Step 4: MCP Server
# ---------------------------------------------------------------------------

def _find_server_dir(ctx: SetupContext) -> Path | None:
    candidates: list[Path] = []
    if ctx.answers.get("server_dir"):
        candidates.append(Path(ctx.answers["server_dir"]).expanduser())
    info = config.server_install()
    if info.get("dir"):
        candidates.append(Path(info["dir"]).expanduser())
    candidates.append(Path(__file__).resolve().parent.parent / "server")
    for c in candidates:
        if (c / "install.sh").is_file():
            return c.resolve()
    return None


def _show_server_journal(lines: int = 20) -> None:
    try:
        r = subprocess.run(
            ["journalctl", "--user", "-u", "agy-at-home-server", "-u", "agy-at-home-tunnel",
             "-n", str(lines), "--no-pager"],
            capture_output=True, text=True, timeout=10,
        )
        out = (r.stdout or r.stderr).strip()
        if out:
            print(f"\nLast {lines} journal lines:")
            for line in out.splitlines()[-lines:]:
                print(f"  {line}")
    except (OSError, subprocess.SubprocessError):
        pass


def _wait_health(url: str, proxy: bool, timeout_s: float, poll_s: float) -> tuple[bool, int, str]:
    deadline = time.monotonic() + timeout_s
    last_code, last_body = 0, ""
    first = True
    while True:
        code, body = doctor._get(url, proxy=proxy, timeout=5)
        last_code, last_body = code, body
        if code == 200:
            if not first:
                print()
            return True, code, body
        if time.monotonic() >= deadline:
            if not first:
                print()
            return False, last_code, last_body
        if first:
            sys.stdout.write(f"  Waiting for {url} ")
            first = False
        sys.stdout.write(".")
        sys.stdout.flush()
        time.sleep(min(poll_s, max(0.05, deadline - time.monotonic())))


def _unit_active(unit: str = "agy-at-home-server") -> bool:
    try:
        r = subprocess.run(["systemctl", "--user", "is-active", unit], capture_output=True, text=True, timeout=5)
        return r.stdout.strip() == "active"
    except (OSError, subprocess.SubprocessError):
        return False


def check_server(ctx: SetupContext) -> tuple[bool, str]:
    if not _unit_active():
        return False, "agy-at-home-server.service is not running"
    port = _current_port(ctx)
    url = ctx.answers.get("public_url", "").rstrip("/")
    local_code, _ = doctor._get(f"http://127.0.0.1:{port}/health", timeout=3)
    if local_code != 200:
        return False, f"local server not healthy on port {port}"
    if url:
        pub_code, _ = doctor._get(f"{url}/health", proxy=True, timeout=5)
        if pub_code != 200:
            return False, f"public URL {url}/health returned {pub_code}"
    return True, f"healthy on 127.0.0.1:{port} and {url}"


def run_server(ctx: SetupContext) -> None:
    server_dir = _find_server_dir(ctx)
    while server_dir is None:
        raw = ctx.ask("Path to the agy-at-home server/ folder: ")
        cand = Path(raw).expanduser()
        if (cand / "install.sh").is_file():
            server_dir = cand.resolve()
        else:
            fail_line(f"install.sh not found in {cand}")

    ctx.answers["server_dir"] = str(server_dir)
    config.set_config_value("AGY_AT_HOME_SERVER_DIR", str(server_dir), path=ctx.config_path)

    port = _current_port(ctx)
    public_url = ctx.answers["public_url"]
    mode_arg = "full" if ctx.answers.get("access_mode", "full") == "full" else ctx.answers["workspace"]
    cmd = [str(server_dir / "install.sh"), public_url, mode_arg]
    tunnel_type = ctx.answers.get("tunnel_type", "")
    if tunnel_type == "cloudflare" and ctx.answers.get("tunnel_config"):
        cmd += ["--tunnel", ctx.answers["tunnel_config"]]
    elif tunnel_type == "ngrok" and ctx.answers.get("ngrok_domain"):
        cmd += ["--ngrok", ctx.answers["ngrok_domain"]]
    else:
        cmd += ["--no-tunnel"]

    while True:
        print(f"Running: {' '.join(cmd)}")
        env = dict(os.environ, PORT=str(port))
        local_bin = str(Path.home() / ".local" / "bin")   # where uv's installer puts it, maybe not on PATH yet
        if local_bin not in env.get("PATH", "").split(":"):
            env["PATH"] = local_bin + ":" + env.get("PATH", "")
        r = subprocess.run(cmd, env=env)
        if r.returncode != 0:
            fail_line(f"server/install.sh exited {r.returncode}")
            _show_server_journal(20)
            if not ctx.confirm("Retry server install?", default=True, safe_for_yes=False):
                raise RuntimeError("server install failed")
            continue

        time.sleep(min(2.0, ctx.poll_interval * 2))
        if not _unit_active():
            fail_line("agy-at-home-server.service isn't running.",
                      f"If another server (an older install) already uses port {port}, stop it first, "
                      "or set a different PORT in ~/.config/agy-at-home/server.env.")
            _show_server_journal(20)
            if ctx.confirm("Retry server install?", default=True, safe_for_yes=False):
                continue
            raise RuntimeError("agy-at-home-server.service is not running")

        local_url = f"http://127.0.0.1:{port}/health"
        ok_local, code, body = _wait_health(local_url, proxy=False, timeout_s=min(15.0, ctx.health_timeout), poll_s=min(1.0, ctx.poll_interval))
        if ok_local:
            ok_line(f"Local server healthy ({local_url})")
        else:
            fail_line(f"Local server did not answer on {local_url} ({code or body})", "Check `agy-at-home server logs` and PORT in server.env.")
            _show_server_journal(20)
            if ctx.confirm("Retry server check?", default=True, safe_for_yes=False):
                continue
            raise RuntimeError("local server health check failed")

        pub_health = f"{public_url.rstrip('/')}/health"
        while True:   # the server is fine at this point; only the public route is retried
            ok_pub, code, body = _wait_health(pub_health, proxy=True, timeout_s=ctx.health_timeout,
                                              poll_s=ctx.poll_interval)
            if ok_pub:
                ok_line(f"Public URL healthy ({pub_health})")
                break
            fail_line(
                f"Public URL did not answer at {pub_health} ({code or body})",
                "Check that your tunnel or reverse proxy is running and DNS has propagated.",
            )
            if not ctx.confirm("Retry the public URL check?", default=True, safe_for_yes=False):
                raise RuntimeError("public URL health check failed")
        break

    # Offer loginctl enable-linger so the server survives logout / reboot.
    user = os.environ.get("USER", "")
    linger_on = False
    if user and shutil.which("loginctl"):
        try:
            lr = subprocess.run(["loginctl", "show-user", user, "-p", "Linger"], capture_output=True, text=True, timeout=5)
            linger_on = "yes" in lr.stdout.lower()
        except (OSError, subprocess.SubprocessError):
            pass
    if linger_on:
        ok_line("systemd linger is enabled (server stays running after logout/reboot)")
    else:
        print()
        print("Optional: enable systemd linger so the server keeps running when you're logged out or after a reboot:")
        print(f"  sudo loginctl enable-linger {user or '$USER'}")
        if not ctx.yes:
            ctx.wait_enter("Run that in another terminal if you want, then press Enter to continue... ")


# ---------------------------------------------------------------------------
# Step 5: Google sign-in in the bridge browser
# ---------------------------------------------------------------------------

def _is_headless() -> bool:
    return sys.platform.startswith("linux") and not (
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY") or os.environ.get("AGY_AT_HOME_DISPLAY")
    )


def _print_vnc_hint() -> None:
    print("  On a headless machine, view the virtual display over VNC:")
    print("    # on this machine:  x11vnc -display :99 -localhost -nopw -once &")
    print("    # on your laptop:   ssh -L 5900:127.0.0.1:5900 you@this-machine")
    print("    # then open a VNC viewer at localhost:5900")


def check_sign_in(ctx: SetupContext) -> tuple[bool, str]:
    acct = ctx.answers.get("account") or os.environ.get("AGY_AT_HOME_ACCOUNT")
    if not acct:
        return False, "Google account not configured"
    conf = config.read_env_file(ctx.config_path)
    if conf.get("AGY_AT_HOME_ACCOUNT") != acct:
        return False, f"AGY_AT_HOME_ACCOUNT not saved in {ctx.config_path}"
    return True, f"account {acct}"


def run_sign_in(ctx: SetupContext) -> None:
    from agy_at_home import bridge

    connector = ctx.answers.get("connector") or os.environ.get("AGY_AT_HOME_CONNECTOR") or DEFAULT_CONNECTOR
    while True:
        try:
            bridge.ensure_browser()
            ok_line("Bridge browser is running")
        except Exception as e:
            fail_line(f"Could not start the bridge browser: {e}")
            if _is_headless():
                _print_vnc_hint()
            ctx.wait_enter("Fix the browser issue and press Enter to retry... ")
            continue

        _open_url_in_bridge_browser("https://gemini.google.com")
        print("\nSign in to Google in the bridge browser window (it shows https://gemini.google.com).")
        print("Use a personal Google account (18+, US, Gemini Apps History on, English).")
        if _is_headless():
            _print_vnc_hint()
        else:
            print(_dim("  (Headless machine? View :99 via x11vnc -display :99 -localhost -nopw -once & + SSH -L 5900:127.0.0.1:5900)"))

        if not ctx.yes:
            ctx.wait_enter("Press Enter once you have signed in... ")

        default_acct = ctx.answers.get("account") or os.environ.get("AGY_AT_HOME_ACCOUNT", "")
        prompt = f"Google account email to use{f' [{default_acct}]' if default_acct else ''}: "
        email = default_acct if (ctx.yes and default_acct) else ctx.ask(prompt, default=default_acct)
        if not email or "@" not in email:
            fail_line("Please enter a valid email address.")
            continue

        print(f"Checking account {email} in the bridge browser...")
        try:
            probe = bridge.probe_account(email, connector)
        except Exception as e:
            fail_line(f"Account check failed: {e}", "Make sure you signed in to that account in the bridge browser.")
            continue

        shown = probe.get("account") or email
        ok_line(f"Verified Google account: {shown}")
        ctx.answers["account"] = email
        ctx.answers["probe"] = probe
        config.set_config_value("AGY_AT_HOME_ACCOUNT", email, path=ctx.config_path)
        return


# ---------------------------------------------------------------------------
# Step 6: Plan check
# ---------------------------------------------------------------------------

def check_plan(ctx: SetupContext) -> tuple[bool, str]:
    model = ctx.answers.get("model")
    if model in config.VALID_MODELS:
        return True, f"default model: {model}"
    return False, "plan not checked yet"


def run_plan(ctx: SetupContext) -> None:
    from agy_at_home import bridge

    probe = ctx.answers.get("probe")
    fresh = "sign_in" in getattr(ctx, "ran_steps", set())   # sign-in probed the account moments ago
    if not fresh or not isinstance(probe, dict) or "modes" not in probe:
        account = ctx.answers.get("account") or os.environ.get("AGY_AT_HOME_ACCOUNT", "")
        connector = ctx.answers.get("connector") or os.environ.get("AGY_AT_HOME_CONNECTOR") or DEFAULT_CONNECTOR
        probe = bridge.probe_account(account, connector)
        ctx.answers["probe"] = probe

    modes = probe.get("modes") or {}
    task_mode = bool(probe.get("task_mode"))

    avail = [m for m in ("deep", "code", "fast", "auto") if modes.get(m)]
    unavail = [m for m in ("deep", "code", "fast", "auto") if not modes.get(m)]
    ok_line(f"Available modes: {', '.join(avail) if avail else 'none'}")
    if unavail:
        warn_line(f"Unavailable modes: {', '.join(unavail)}")
    if task_mode:
        ok_line("Task mode: yes")
    else:
        warn_line("Task mode: no")

    if not modes.get("deep"):
        print()
        print("Accounts without a paid Google AI plan only get Auto mode and no Task mode.")
        print("AGY at Home still works with `-m auto` — saving AGY_AT_HOME_MODEL=auto as your default.")
        chosen_model = "auto"
    else:
        chosen_model = "deep"

    ctx.answers["model"] = chosen_model
    config.set_config_value("AGY_AT_HOME_MODEL", chosen_model, path=ctx.config_path)
    ok_line(f"Saved AGY_AT_HOME_MODEL={chosen_model} in {ctx.config_path}")


# ---------------------------------------------------------------------------
# Step 7: Connector
# ---------------------------------------------------------------------------

def _read_oauth_ids(oauth_path: Path) -> tuple[set[str], set[str]]:
    """Return (refresh_token_ids, ids of clients that hold a refresh token) from <STATE_DIR>/oauth.json.

    A refresh token is replaced every time any connection renews, so a new token alone doesn't mean
    a new connector. Adding a custom app registers a new OAuth client, so setup watches client ids."""
    try:
        data = json.loads(oauth_path.read_text())
    except (OSError, ValueError):
        return set(), set()
    if not isinstance(data, dict):
        return set(), set()
    refresh = data.get("refresh")
    if not isinstance(refresh, dict):
        return set(), set()
    clients = {v.get("client_id") for v in refresh.values() if isinstance(v, dict) and v.get("client_id")}
    return set(refresh.keys()), clients


def _read_passphrase(state_dir: Path) -> str:
    try:
        return (state_dir / "passphrase").read_text().strip()
    except OSError:
        return "(run `agy-at-home server passphrase` to view)"


def format_connector_box(account: str, url_prefix: str, mcp_url: str, passphrase: str, connector_name: str) -> str:
    prefix = (url_prefix or DEFAULT_URL_PREFIX).rstrip("/")
    lines = [
        f"Add the connector in Gemini (account: {account})",
        f"  1. Open: {prefix}/customize/connectors",
        '  2. Click "+" (Create custom app) at the top right',
        f"  3. MCP Server URL:  {mcp_url}",
        '     then click "Next"',
        '  4. Tick "I understand and accept…", then click "Connect"',
        '  5. Google asks "Link your Google Account and … account": click "Agree and continue"',
        '  6. A page "Authorize AGY at Home" from your machine opens.',
        f"     Passphrase:  {passphrase}",
        '     then click "Authorize"',
        f'  7. "Save your custom app": App name:  {connector_name}',
        '     then click "Connect"',
    ]
    return _render_box(lines)


def format_permissions_hint(url_prefix: str, connector_name: str) -> str:
    prefix = (url_prefix or DEFAULT_URL_PREFIX).rstrip("/")
    return _render_box([
        "Last step: let it work without asking before every tool call",
        f"  1. Open: {prefix}/customize/connectors",
        f'  2. Under "Custom apps", click "{connector_name}"',
        '  3. Under "Available actions", set "Read only" and "Write / delete" to "Allow"',
    ])


def _open_url_in_bridge_browser(url: str) -> bool:
    from agy_at_home import bridge
    # A new tab: "open" would navigate whatever tab is active, which may be one the user is working in.
    cmd = [*config.AGENT_BROWSER, "--session", "agyh-setup", "--cdp", str(config.CDP_PORT), "tab", "new", url]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30, env=bridge._env())
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _verify_connector_name(ctx: SetupContext, account: str, connector_name: str) -> str:
    from agy_at_home import bridge

    while True:
        try:
            probe = bridge.probe_account(account, connector_name)
            ctx.answers["probe"] = probe
        except Exception as e:
            fail_line(f"Could not verify connector in Gemini: {e}")
            if not ctx.confirm("Retry verification?", default=True, safe_for_yes=False):
                return connector_name
            continue

        if probe.get("connector"):
            ok_line(f'Connector "{connector_name}" found in Gemini')
            ctx.answers["connector"] = connector_name
            return connector_name

        fail_line(
            f'Connector "{connector_name}" was not found in Gemini\'s @ menu.',
            f'Either rename it to "{connector_name}" in Gemini, or enter the exact name you gave it.',
        )
        new_name = ctx.ask(f'Connector name (leave empty to re-check "{connector_name}"): ', default="")
        if new_name:
            connector_name = new_name
            ctx.answers["connector"] = connector_name
            config.set_config_value("AGY_AT_HOME_CONNECTOR", connector_name, path=ctx.config_path)
            ok_line(f"Saved AGY_AT_HOME_CONNECTOR={connector_name}")


def check_connector(ctx: SetupContext) -> tuple[bool, str]:
    state_dir = config.server_state_dir()
    refresh_ids, _ = _read_oauth_ids(state_dir / "oauth.json")
    if refresh_ids:
        return True, f"OAuth connected ({len(refresh_ids)} token(s))"
    return False, "no OAuth refresh token in oauth.json yet"


def run_connector(ctx: SetupContext) -> None:
    state_dir = config.server_state_dir()
    oauth_path = state_dir / "oauth.json"
    passphrase = _read_passphrase(state_dir)
    account = ctx.answers.get("account") or os.environ.get("AGY_AT_HOME_ACCOUNT", "")
    connector_name = ctx.answers.get("connector") or os.environ.get("AGY_AT_HOME_CONNECTOR") or DEFAULT_CONNECTOR
    probe = ctx.answers.get("probe") or {}
    url_prefix = probe.get("url_prefix") or DEFAULT_URL_PREFIX
    public_url = ctx.answers.get("public_url") or config.server_install().get("env", {}).get("PUBLIC_URL", "")
    mcp_url = f"{public_url.rstrip('/')}/mcp"

    initial_refresh, initial_clients = _read_oauth_ids(oauth_path)
    if initial_refresh:
        if ctx.confirm("Your server already has a saved OAuth connection. Already connected?", default=True):
            ok_line("Using existing OAuth connection")
            _verify_connector_name(ctx, account, connector_name)
            return

    print()
    print(format_connector_box(account, url_prefix, mcp_url, passphrase, connector_name))
    print()

    connectors_url = f"{url_prefix.rstrip('/')}/customize/connectors"
    if ctx.confirm("Open that URL in the bridge browser?", default=False):
        if _open_url_in_bridge_browser(connectors_url):
            ok_line(f"Opened {connectors_url}")
        else:
            warn_line(f"Could not open automatically — open {connectors_url} manually.")

    print('Waiting for Gemini to connect… (Ctrl+C to stop; run "agy-at-home setup" to continue later)')
    start = time.monotonic()
    while True:
        _, cur_clients = _read_oauth_ids(oauth_path)
        if cur_clients - initial_clients:
            print()
            ok_line("Gemini connected to your server")
            print()
            print(format_permissions_hint(url_prefix, connector_name))
            ctx.wait_enter('Press Enter once the app is saved (and, if you like, set to "Allow")... ')
            break
        elapsed = int(time.monotonic() - start)
        if sys.stdout.isatty():
            sys.stdout.write(f"\r  Waiting for Gemini to connect… {elapsed}s ")
            sys.stdout.flush()
        time.sleep(ctx.poll_interval)

    _verify_connector_name(ctx, account, connector_name)


# ---------------------------------------------------------------------------
# Step 8: Live test
# ---------------------------------------------------------------------------

def check_live_test(ctx: SetupContext) -> tuple[bool, str]:
    if "live_test" in ctx.state.get("done", []):
        return True, "live test passed"
    return False, "not run yet"


def run_live_test(ctx: SetupContext) -> None:
    while True:
        print("Running live end-to-end test (same as `agy-at-home doctor --live`)...")
        report = doctor.Report()
        doctor.live_test(report, bridge_ok=True)
        if report.fails == 0:
            ok_line("Live test passed!")
            break
        fail_line(
            "Live test failed.",
            'If Gemini kept asking for permission, set the app\'s "Available actions" to "Allow" '
            '(Customize → Connectors → Custom apps → the app).',
        )
        if not ctx.confirm("Retry live test?", default=True, safe_for_yes=False):
            raise RuntimeError("live test failed")

    print()
    print(_bold("Setup complete!"))
    print(f"  Public URL:  {ctx.answers.get('public_url', '')}")
    print(f"  Access mode: {ctx.answers.get('access_mode', 'full')}")
    print(f"  Account:     {ctx.answers.get('account', '')}")
    print(f"  Model:       {ctx.answers.get('model', config.DEFAULT_MODEL)}")
    print(f"  Connector:   {ctx.answers.get('connector', DEFAULT_CONNECTOR)}")
    print()
    print("Next steps:")
    print('  agy-at-home ask "summarize this repo"')
    print("  agy-at-home config t3      # T3 Code settings snippet")
    print("  agy-at-home config zed     # Zed settings snippet")


STEPS: list[Step] = [
    Step("requirements", "Requirements", check_requirements, run_requirements),
    Step("access", "Access mode", check_access, run_access),
    Step("public_url", "Public URL", check_public_url, run_public_url),
    Step("server", "MCP server", check_server, run_server),
    Step("sign_in", "Google sign-in", check_sign_in, run_sign_in),
    Step("plan", "Plan check", check_plan, run_plan),
    Step("connector", "Connector", check_connector, run_connector),
    Step("live_test", "Live test", check_live_test, run_live_test),
]


def _resolve_step_index(token: str) -> int | None:
    if token.isdigit():
        idx = int(token) - 1
        if 0 <= idx < len(STEPS):
            return idx
        return None
    low = token.strip().lower()
    for i, step in enumerate(STEPS):
        if step.name == low:
            return i
    return None


def print_status(state: dict[str, Any]) -> None:
    done = set(state.get("done") or [])
    print(f"agy-at-home {VERSION} setup status:")
    for i, step in enumerate(STEPS, 1):
        mark = _green("✓") if step.name in done else " "
        label = "done" if step.name in done else "pending"
        print(f"  [{mark}] {i}. {step.title:<16} ({step.name}) — {label}")
    answers = state.get("answers") or {}
    if answers.get("public_url"):
        print(f"\n  Public URL: {answers['public_url']}")
    if answers.get("account"):
        print(f"  Account:    {answers['account']}")
    if answers.get("model"):
        print(f"  Model:      {answers['model']}")


def run_setup(
    *,
    restart: bool = False,
    from_step: str | None = None,
    status_only: bool = False,
    yes: bool = False,
    state_path: Path | None = None,
    config_path: Path | None = None,
    poll_interval: float = POLL_INTERVAL_SECONDS,
    health_timeout: float = HEALTH_TIMEOUT_SECONDS,
    input_fn: Callable[[str], str] = input,
    is_tty: bool | None = None,
) -> int:
    s_path = state_path or setup_state_path()
    c_path = config_path or config_file_path()
    state = load_state(s_path)

    if status_only:
        print_status(state)
        return 0

    tty = sys.stdin.isatty() if is_tty is None else is_tty
    if not tty:
        print_status(state)
        print('\nRun "agy-at-home setup" in an interactive terminal.', file=sys.stderr)
        return 2

    if restart:
        state = {"version": STATE_VERSION, "done": [], "answers": {}, "completed": False, "updated": _now_iso()}
        save_state(state, s_path)

    if from_step is not None:
        start_idx = _resolve_step_index(from_step)
        if start_idx is None:
            names = ", ".join(s.name for s in STEPS)
            print(f"Unknown step {from_step!r}. Valid steps (or 1-{len(STEPS)}): {names}", file=sys.stderr)
            return 2
        keep = {s.name for s in STEPS[:start_idx]}
        state["done"] = [name for name in state.get("done", []) if name in keep]
        state["completed"] = False
        save_state(state, s_path)

    ctx = SetupContext(
        state=state,
        state_path=s_path,
        config_path=c_path,
        yes=yes,
        poll_interval=poll_interval,
        health_timeout=health_timeout,
        input_fn=input_fn,
    )

    done_indices = [i for i, s in enumerate(STEPS, 1) if s.name in state.get("done", [])]
    if done_indices:
        summary = _format_done_range(done_indices)
        print(f'Resuming setup ({summary}). Press Ctrl+C any time; run "agy-at-home setup" again to continue.')
    else:
        print(f'AGY at Home {VERSION} guided setup. Press Ctrl+C any time; run "agy-at-home setup" again to continue.')

    total = len(STEPS)
    ran = ctx.ran_steps
    for idx, step in enumerate(STEPS, 1):
        try:
            # Once a step is (re)done, later steps may depend on what changed: redo them too.
            if step.name in state["done"] and not ran:
                passed, detail = step.check(ctx)
                if passed:
                    ok_line(f"Step {idx} of {total}: {step.title} — {detail}")
                    continue
                warn_line(f"Step {idx} of {total}: {step.title} needs attention ({detail}) — re-running.")
            later = {s.name for s in STEPS[idx - 1:]}
            state["done"] = [n for n in state["done"] if n not in later]
            ctx.save()
            ran.add(step.name)

            print(f"\n{_bold(f'Step {idx} of {total}: {step.title}')}")
            step.run(ctx)
            if step.name not in state["done"]:
                state["done"].append(step.name)
            ctx.save()
        except (KeyboardInterrupt, EOFError):
            ctx.save()
            print(f'\nSetup paused at step {idx} ({step.title}). Run "agy-at-home setup" to continue.')
            return 130
        except Exception as e:   # a step gave up (e.g. server install failed): keep progress, no traceback
            ctx.save()
            fail_line(f"Step {idx} of {total} ({step.title}) stopped: {e}",
                      'Fix the problem above, then run "agy-at-home setup" to continue from this step.')
            return 1

    state["completed"] = True
    ctx.save()
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="agy-at-home setup",
        description="Guided, resumable setup from a fresh install to a working connector.",
    )
    p.add_argument("--restart", action="store_true", help="forget saved answers and start over")
    p.add_argument("--from", dest="from_step", default=None, metavar="STEP",
                   help="redo setup starting from STEP (name or number 1-8)")
    p.add_argument("--status", action="store_true", help="print step status and exit")
    p.add_argument("--yes", "-y", action="store_true", help="accept defaults where safe (still waits for human-only actions)")
    try:
        args = p.parse_args(argv)
    except SystemExit as e:
        return int(e.code) if isinstance(e.code, int) else 2

    return run_setup(
        restart=args.restart,
        from_step=args.from_step,
        status_only=args.status,
        yes=args.yes,
    )
