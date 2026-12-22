"""Tailscale and Tailscale Funnel preflight checks (required for Hermes Agent integration).

Stdlib only. Never falls back to Cloudflare Tunnel, ngrok, or quick tunnels.
"""

from __future__ import annotations

import dataclasses
import json
import re
import shlex
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from agy_at_home import VERSION, config, system


@dataclasses.dataclass(frozen=True)
class TailscaleStatus:
    """Result of validating Tailscale + Tailscale Funnel readiness."""

    installed: bool
    daemon_running: bool
    backend_state: str
    dns_name: str
    public_url: str
    funnel_active: bool
    funnel_https_ports: tuple[int, ...]
    funnel_target_match: bool
    configured_public_url: str
    public_url_matches: bool
    ok: bool
    errors: tuple[str, ...]
    remediation: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


class TailscaleError(RuntimeError):
    """Raised when Tailscale or Tailscale Funnel preflight fails."""

    def __init__(self, status: TailscaleStatus, exit_code: int = 8) -> None:
        self.status = status
        self.exit_code = exit_code
        lines = list(status.errors)
        if status.remediation:
            lines.append("Fix:")
            lines.extend(f"  {cmd}" for cmd in status.remediation)
        super().__init__("\n".join(lines) or "Tailscale Funnel preflight failed")


def _run_ts(cmd: list[str], timeout: float = 10.0) -> tuple[int, str, str]:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return res.returncode, res.stdout or "", res.stderr or ""
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, "", str(exc)


def _parse_funnel_text(text: str, dns_name: str, target_port: int) -> tuple[bool, tuple[int, ...], bool]:
    """Parse plain-text `tailscale funnel status` output.

    Returns (funnel_active, https_ports, target_match).
    """
    if not text or not text.strip():
        return False, (), False
    lower = text.lower()
    if "no serve config" in lower or "funnel is not" in lower:
        return False, (), False

    dns_lower = dns_name.rstrip(".").lower()
    current_funnel = False
    current_port = 443
    matched_ports: list[int] = []
    any_funnel = False

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m_url = re.match(r"^https://([^\s/:]+)(?::(\d+))?", line, re.I)
        if m_url:
            host = m_url.group(1).rstrip(".").lower()
            https_port = int(m_url.group(2)) if m_url.group(2) else 443
            is_funnel = "(funnel on)" in line.lower()
            if is_funnel and (not dns_lower or host == dns_lower):
                current_funnel = True
                current_port = https_port
                any_funnel = True
            else:
                current_funnel = False
            continue
        if current_funnel:
            m_proxy = re.search(
                r"proxy\s+http://(?:127\.0\.0\.1|localhost|\[::1\]):(\d+)",
                line,
                re.I,
            )
            if m_proxy and int(m_proxy.group(1)) == target_port:
                if current_port not in matched_ports:
                    matched_ports.append(current_port)
    return any_funnel, tuple(matched_ports), bool(matched_ports)


def _inspect_funnel(ts_bin: str, dns_name: str, target_port: int) -> tuple[bool, tuple[int, ...], bool, str]:
    """Inspect active Tailscale Funnel rules for `target_port`.

    Tries `tailscale funnel status --json`, then `tailscale funnel status`, then
    `tailscale serve status --json`.
    Returns (funnel_active, matched_https_ports, target_match, detail_error).
    """
    rc, out, err = _run_ts([ts_bin, "funnel", "status", "--json"])
    if rc == 0 and out.strip():
        try:
            data = json.loads(out)
        except ValueError:
            data = None
        if isinstance(data, dict):
            parsed = system.parse_funnel_config(out, dns_name)
            any_funnel = any(fp.allow_funnel and bool(fp.handlers) for fp in parsed.values())
            ours = system.find_our_funnel_ports(out, dns_name, target_port)
            ports = tuple(hp for hp, _ in ours)
            return any_funnel, ports, bool(ports), ""

    rc_txt, out_txt, err_txt = _run_ts([ts_bin, "funnel", "status"])
    if rc_txt == 0 and out_txt.strip():
        try:
            data = json.loads(out_txt)
        except ValueError:
            data = None
        if isinstance(data, dict):
            parsed = system.parse_funnel_config(out_txt, dns_name)
            any_funnel = any(fp.allow_funnel and bool(fp.handlers) for fp in parsed.values())
            ours = system.find_our_funnel_ports(out_txt, dns_name, target_port)
            ports = tuple(hp for hp, _ in ours)
            return any_funnel, ports, bool(ports), ""
        any_funnel, ports, matched = _parse_funnel_text(out_txt, dns_name, target_port)
        return any_funnel, ports, matched, ""

    raw_serve = system.tailscale_serve_status(use_sudo=False)
    if raw_serve.strip():
        parsed = system.parse_funnel_config(raw_serve, dns_name)
        any_funnel = any(fp.allow_funnel and bool(fp.handlers) for fp in parsed.values())
        ours = system.find_our_funnel_ports(raw_serve, dns_name, target_port)
        ports = tuple(hp for hp, _ in ours)
        return any_funnel, ports, bool(ports), ""

    detail = (err or err_txt).strip()
    return False, (), False, detail


def _url_matches_funnel(configured_url: str, dns_name: str, https_ports: tuple[int, ...]) -> bool:
    """Return True if configured PUBLIC_URL points to the Tailscale Funnel HTTPS hostname."""
    if not configured_url or not dns_name:
        return False
    try:
        parsed = urllib.parse.urlsplit(configured_url.strip())
    except ValueError:
        return False
    if parsed.scheme.lower() != "https":
        return False
    host = (parsed.hostname or "").rstrip(".").lower()
    if host != dns_name.rstrip(".").lower():
        return False
    url_port = parsed.port or 443
    if https_ports:
        return url_port in https_ports
    return url_port == 443


def check_tailscale_funnel(
    port: int | None = None,
    configured_public_url: str | None = None,
) -> TailscaleStatus:
    """Run all Tailscale + Funnel preflight checks without falling back to other tunnels."""
    srv_env = config.server_install().get("env") or {}
    if port is None:
        raw_port = srv_env.get("PORT", str(system.DEFAULT_PORT))
        try:
            port = int(raw_port)
        except ValueError:
            port = system.DEFAULT_PORT
    if configured_public_url is None:
        configured_public_url = (srv_env.get("PUBLIC_URL") or "").strip().rstrip("/")
    else:
        configured_public_url = configured_public_url.strip().rstrip("/")

    me = system.current_user()
    errors: list[str] = []
    remediation: list[str] = []

    ts_bin = shutil.which("tailscale")
    if not ts_bin:
        errors.append("Tailscale CLI (`tailscale`) is not installed.")
        remediation.append("Install Tailscale: https://tailscale.com/download")
        remediation.append("sudo systemctl enable --now tailscaled")
        return TailscaleStatus(
            installed=False,
            daemon_running=False,
            backend_state="",
            dns_name="",
            public_url="",
            funnel_active=False,
            funnel_https_ports=(),
            funnel_target_match=False,
            configured_public_url=configured_public_url,
            public_url_matches=False,
            ok=False,
            errors=tuple(errors),
            remediation=tuple(remediation),
        )

    rc, out, err = _run_ts([ts_bin, "status", "--json"])
    combined_err = f"{err} {out}".lower()
    if rc != 0 and not out.strip():
        daemon_down = (
            "failed to connect" in combined_err
            or "tailscaled" in combined_err
            or "not running" in combined_err
            or "no such file" in combined_err
        )
        errors.append(
            "tailscaled daemon is not running."
            if daemon_down
            else f"`tailscale status --json` failed: {(err or out).strip() or f'exit {rc}'}"
        )
        remediation.append("sudo systemctl enable --now tailscaled")
        remediation.append("tailscale up")
        return TailscaleStatus(
            installed=True,
            daemon_running=False,
            backend_state="",
            dns_name="",
            public_url="",
            funnel_active=False,
            funnel_https_ports=(),
            funnel_target_match=False,
            configured_public_url=configured_public_url,
            public_url_matches=False,
            ok=False,
            errors=tuple(errors),
            remediation=tuple(remediation),
        )

    try:
        status_data = json.loads(out) if out.strip() else {}
    except ValueError:
        status_data = {}
    if not isinstance(status_data, dict):
        status_data = {}

    backend_state = str(status_data.get("BackendState") or "")
    self_info = status_data.get("Self") if isinstance(status_data.get("Self"), dict) else {}
    dns_name = str(self_info.get("DNSName") or "").rstrip(".")

    if backend_state != "Running":
        errors.append(f"Tailscale is not authenticated/running (BackendState={backend_state or 'unknown'}).")
        if backend_state in ("NeedsLogin", "NeedsMachineAuth"):
            remediation.append("tailscale up")
        elif backend_state in ("Stopped", "NoState", ""):
            remediation.append("sudo systemctl enable --now tailscaled")
            remediation.append("tailscale up")
        else:
            remediation.append("tailscale status")
            remediation.append("tailscale up")
        return TailscaleStatus(
            installed=True,
            daemon_running=backend_state != "",
            backend_state=backend_state,
            dns_name=dns_name,
            public_url=f"https://{dns_name}" if dns_name else "",
            funnel_active=False,
            funnel_https_ports=(),
            funnel_target_match=False,
            configured_public_url=configured_public_url,
            public_url_matches=False,
            ok=False,
            errors=tuple(errors),
            remediation=tuple(remediation),
        )

    if not dns_name:
        errors.append("Tailscale MagicDNS hostname (Self.DNSName) is empty.")
        remediation.append("Enable MagicDNS and HTTPS Certificates in the Tailscale admin console.")
        return TailscaleStatus(
            installed=True,
            daemon_running=True,
            backend_state=backend_state,
            dns_name="",
            public_url="",
            funnel_active=False,
            funnel_https_ports=(),
            funnel_target_match=False,
            configured_public_url=configured_public_url,
            public_url_matches=False,
            ok=False,
            errors=tuple(errors),
            remediation=tuple(remediation),
        )

    funnel_active, funnel_ports, target_match, funnel_err = _inspect_funnel(ts_bin, dns_name, port)
    chosen_https_port = funnel_ports[0] if funnel_ports else 443
    expected_public_url = system.funnel_url(dns_name, chosen_https_port)

    if not target_match:
        if funnel_err and "access denied" in funnel_err.lower():
            errors.append(f"Cannot inspect Tailscale Funnel status: {funnel_err}")
            remediation.append(f"sudo tailscale set --operator={shlex.quote(me)}")
        elif funnel_active:
            errors.append(
                f"Tailscale Funnel is active on {dns_name}, but not routing HTTPS traffic to 127.0.0.1:{port}."
            )
        else:
            errors.append(
                f"Tailscale Funnel is not active for 127.0.0.1:{port}."
            )
        remediation.append(f"sudo tailscale set --operator={shlex.quote(me)}")
        remediation.append(f"tailscale funnel --bg {port}")
        remediation.append("Ensure MagicDNS, HTTPS Certificates, and Funnel are enabled in your Tailscale admin console.")

    if configured_public_url:
        public_url_matches = _url_matches_funnel(configured_public_url, dns_name, funnel_ports)
        if not public_url_matches:
            errors.append(
                f"Configured PUBLIC_URL ({configured_public_url}) does not match Tailscale Funnel URL ({expected_public_url})."
            )
            remediation.append(
                f"Update PUBLIC_URL={expected_public_url} in ~/.config/agy-at-home/server.env and run: agy-at-home server restart"
            )
    else:
        public_url_matches = False
        errors.append(
            f"PUBLIC_URL is not set in server.env (expected {expected_public_url})."
        )
        remediation.append(
            f"Set PUBLIC_URL={expected_public_url} in ~/.config/agy-at-home/server.env and run: agy-at-home server restart"
        )

    # Deduplicate remediation while preserving order.
    dedup_remediation = tuple(dict.fromkeys(remediation))
    ok = not errors
    return TailscaleStatus(
        installed=True,
        daemon_running=True,
        backend_state=backend_state,
        dns_name=dns_name,
        public_url=expected_public_url,
        funnel_active=funnel_active,
        funnel_https_ports=funnel_ports,
        funnel_target_match=target_match,
        configured_public_url=configured_public_url,
        public_url_matches=public_url_matches,
        ok=ok,
        errors=tuple(errors),
        remediation=dedup_remediation,
    )


def require_tailscale_funnel(
    port: int | None = None,
    configured_public_url: str | None = None,
) -> TailscaleStatus:
    """Validate Tailscale + Funnel readiness or raise TailscaleError."""
    status = check_tailscale_funnel(port=port, configured_public_url=configured_public_url)
    if not status.ok:
        raise TailscaleError(status)
    return status


def _http_probe(url: str, *, use_proxy: bool = False, timeout: float = 5.0) -> tuple[int, str]:
    opener = urllib.request.build_opener(*([] if use_proxy else [urllib.request.ProxyHandler({})]))
    req = urllib.request.Request(url, headers={"User-Agent": f"agy-at-home/{VERSION}"})
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, resp.read(512).decode(errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except (OSError, ValueError) as exc:
        return 0, str(getattr(exc, "reason", exc))


def check_endpoints(port: int, public_url: str, *, timeout: float = 5.0) -> dict[str, Any]:
    """Verify both local MCP server health and public Funnel `/health` + `/mcp` reachability."""
    local_url = f"http://127.0.0.1:{port}/health"
    local_code, local_detail = _http_probe(local_url, use_proxy=False, timeout=timeout)
    result: dict[str, Any] = {
        "local_url": local_url,
        "local_status": local_code,
        "local_healthy": local_code == 200,
        "local_error": "" if local_code == 200 else local_detail,
        "public_url": public_url,
        "public_health_status": 0,
        "public_healthy": False,
        "public_mcp_url": f"{public_url.rstrip('/')}/mcp" if public_url else "",
        "public_mcp_status": 0,
        "public_mcp_reachable": False,
    }
    if public_url:
        base = public_url.rstrip("/")
        pub_code, _ = _http_probe(f"{base}/health", use_proxy=True, timeout=max(timeout, 8.0))
        result["public_health_status"] = pub_code
        result["public_healthy"] = pub_code == 200

        mcp_code, _ = _http_probe(f"{base}/mcp", use_proxy=True, timeout=max(timeout, 8.0))
        result["public_mcp_status"] = mcp_code
        # Protected MCP endpoint typically returns 401 (OAuth required) or 405 (GET vs POST) when reachable.
        result["public_mcp_reachable"] = mcp_code > 0 and mcp_code not in (502, 503, 504)
    return result
