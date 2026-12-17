"""Machine helpers shared by setup and uninstall: root checks, sudo, ports, Tailscale Funnel.

Stdlib only. Nothing here prompts by itself except through the confirm function a caller passes in.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Callable

SERVER_UNIT = "agy-at-home-server.service"   # always the literal unit server/install.sh writes,
TUNNEL_UNIT = "agy-at-home-tunnel.service"   # never AGY_AT_HOME_SERVER_UNIT (that may name a foreign server)
DEFAULT_PORT = 8791
MAX_PORT = 8891
FUNNEL_HTTPS_PORTS = (443, 8443, 10000)


@dataclasses.dataclass(frozen=True)
class PortChoice:
    port: int            # the port to use
    changed: bool        # True if `preferred` was taken by something else and we moved
    occupied_by: str     # who holds `preferred` when changed: "vm-mcp (pid 4123)", "another program", or ""
    reused_own: bool     # True if `preferred` is held by our own running server (keep using it)


@dataclasses.dataclass(frozen=True)
class FunnelPort:
    https_port: int                    # 443, 8443 or 10000
    allow_funnel: bool                 # AllowFunnel["<dns>:<port>"] is true
    handlers: dict[str, dict[str, Any]]  # Web["<dns>:<port>"]["Handlers"], {} if none
    tcp_non_https: bool                # TCP[port] exists without HTTPS (a raw TCP forward)


def current_user() -> str:
    """Login name of the real uid (pwd), not $USER."""
    raise NotImplementedError


def refuse_root(command: str) -> int | None:
    """If running as root (euid 0): print why not and what to run instead, naming $SUDO_USER when set,
    and return 2. Otherwise return None. `command` is e.g. "agy-at-home setup"."""
    raise NotImplementedError


def run_sudo(cmd: list[str], *, reason: str, confirm_fn: Callable[[str], bool] | None = None) -> int:
    """Run `sudo <cmd>` with the terminal attached (so sudo can ask for the password).

    Prints the reason and the exact command first. If confirm_fn is given it is called with a prompt
    and the command only runs if it returns True. Returns the exit code; -1 if declined; 127 if sudo
    isn't installed (then it prints the command to run as root by hand)."""
    raise NotImplementedError


def run_streamed(cmd: list[str], *, env: dict[str, str] | None = None) -> tuple[int, str]:
    """Run cmd, echoing every output line (stdout+stderr) to our stdout as it arrives, and return
    (exit code, all output). Used for `tailscale up` / `tailscale funnel`, which may print a URL the
    user must open and then wait."""
    raise NotImplementedError


def port_bindable(port: int) -> bool:
    """True if 127.0.0.1:<port> can be bound right now (SO_REUSEADDR, like uvicorn)."""
    raise NotImplementedError


def listener_info(port: int) -> tuple[str, int | None]:
    """(process name, pid) listening on TCP <port> from `ss -ltnpH sport = :<port>`; ("", None) if
    unknown (no ss, or the process belongs to another user)."""
    raise NotImplementedError


def is_our_server_pid(pid: int | None, unit: str = SERVER_UNIT) -> bool:
    """True if the user unit is active and pid is its MainPID or lives in its cgroup
    (`systemctl --user show <unit> -p ActiveState -p MainPID -p ControlGroup`, /proc/<pid>/cgroup)."""
    raise NotImplementedError


def port_is_ours(port: int, unit: str = SERVER_UNIT) -> bool:
    """True if something listens on <port> and it is our server unit. If `ss` can't name the pid,
    fall back to: unit active AND its server.env PORT equals <port>."""
    raise NotImplementedError


def pick_port(preferred: int = DEFAULT_PORT, *, max_port: int = MAX_PORT, unit: str = SERVER_UNIT) -> PortChoice:
    """Keep `preferred` if it is free or held by our own server; otherwise the first bindable port
    above it (at least 8792) up to max_port. Raises RuntimeError if none is free."""
    raise NotImplementedError


def tailscale_serve_status() -> str:
    """Raw `tailscale serve status --json` output, or "" if tailscale is missing/fails."""
    raise NotImplementedError


def parse_funnel_config(raw_json: str, dns: str) -> dict[int, FunnelPort]:
    """Parse serve/funnel status JSON for the three Funnel ports of host <dns> (no trailing dot).
    Always returns all three keys of FUNNEL_HTTPS_PORTS. Bad/empty JSON = everything free."""
    raise NotImplementedError


def proxy_target_port(handler: dict[str, Any]) -> int | None:
    """Local port of a handler like {"Proxy": "http://127.0.0.1:8791"} (also localhost, [::1],
    trailing slash); None if it isn't a local http proxy."""
    raise NotImplementedError


def choose_funnel_https_port(parsed: dict[int, FunnelPort], target_port: int, owned_ports: set[int],
                             prev_https_port: int | None = None) -> tuple[int | None, str]:
    """Pick the Funnel HTTPS port for local <target_port>. Returns (https_port, action), action one of
    "reuse" (only "/" -> target, AllowFunnel on: nothing to do), "replace_stale" (only "/" -> one of our
    old ports in owned_ports), "create" (free, or only "/" -> target without Funnel yet), or (None, "none")
    when all three are used by something else. Preference: reuse > replace_stale (prev_https_port first)
    > create, ports in FUNNEL_HTTPS_PORTS order. Extra paths, other targets or TCP forwards = occupied."""
    raise NotImplementedError


def find_our_funnel_ports(raw_json: str, dns: str, target_port: int) -> list[tuple[int, bool]]:
    """Funnel HTTPS ports (with AllowFunnel on) whose "/" proxies to local <target_port>, as
    (https_port, shared) where shared means the same host:port also has other handlers. The caller
    decides ownership of target_port; uninstall turns off only non-shared entries."""
    raise NotImplementedError


def funnel_url(dns: str, https_port: int) -> str:
    """https://<dns> for 443, else https://<dns>:<port>."""
    raise NotImplementedError
