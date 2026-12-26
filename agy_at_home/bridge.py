#!/usr/bin/python3 -I
"""agy-at-home bridge: hand a question or task about a folder on this computer to the Gemini web app.

  agy-at-home bridge [-C DIR] [--model best|deep|fast|code|auto] [--task] [--new] [--window MIN]
                     [--timeout SEC] [--account EMAIL] [--print-prompt] "question"
  agy-at-home bridge --probe [--account EMAIL]
  (--window 0 = one-shot: the model hands in one answer and stops, no follow-up loop)
  echo "question" | agy-at-home bridge -C DIR

The question is written to DIR/.agy-at-home/questions/qN.md. If a session for DIR is still open,
the model picks it up through `agy-at-home-inbox wait` (via the configured connector's
run_command); otherwise a new chat is opened in the dedicated browser and told about the project
and the question. The model answers by writing DIR/.agy-at-home/answers/qN.md; this command waits
for that file and prints it. Session details go to stderr; only the answer goes to stdout.

Exit codes:
  0  answered (or --probe / --print-prompt succeeded)
  1  timeout, browser, or account error
  2  usage error
  3  Gemini reported no tools in the chat after a retry
  4  --inbox-only found no open session
  5  plan or mode not available for this account
  6  configured connector missing in this account
  7  usage limit reached
  8  MCP server or tunnel is down

Settings (environment variables; all optional except the connector name if you renamed it):
  AGY_AT_HOME_ACCOUNT            Google account to use (also --account). If set, the command stops
                                 when the page shows a different account. If unset, the browser's
                                 default account is used.
  AGY_AT_HOME_CONNECTOR          the connector's name in the web app (default "AGY at Home")
  AGY_AT_HOME_CDP_PORT           browser remote-debugging port (default 9226)
  AGY_AT_HOME_BROWSER            Chromium-based browser executable (name on PATH or full path;
                                 default: first of google-chrome, google-chrome-stable, chromium,
                                 chromium-browser, brave-browser, brave, microsoft-edge,
                                 microsoft-edge-stable, vivaldi, vivaldi-stable)
  AGY_AT_HOME_BROWSER_PROFILE    browser user-data dir (default ~/.config/agy-at-home/browser-profile)
  AGY_AT_HOME_BROWSER_ARGS       extra browser flags, space separated
  AGY_AT_HOME_DISPLAY            DISPLAY to give the browser and agent-browser when the shell has
                                 none (e.g. :99)
  AGY_AT_HOME_AGENT_BROWSER      the agent-browser command (default "agent-browser")
  AGY_AT_HOME_DRIVER             what drives the page: agent-browser (default, any Chromium browser
                                 over CDP) or ardia (the Ardia browser through its own `ardia browse`
                                 command; no debugging port, uses Ardia's own windows and logins)
  AGY_AT_HOME_ARDIA              the ardia command (default "ardia")
  AGY_AT_HOME_ARDIA_DATA_DIR     the folder holding ArdiaControl.json (default: found automatically)
  AGY_AT_HOME_STRIP_PROXY        set to 1 to remove http(s)_proxy variables from browser/health calls
  AGY_AT_HOME_SKIP_SERVER_CHECK  set to 1 to skip the MCP server health check before opening a chat

Using a browser your own way: --print-prompt just prints the prompt to paste into the chat, then
you wait for DIR/.agy-at-home/answers/qN.md yourself.
"""
import argparse
import errno
import fcntl
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path

STATE_FOLDER = ".agy-at-home"
def profile_dir() -> Path:
    """Browser user-data directory, reading AGY_AT_HOME_BROWSER_PROFILE at call time."""
    raw = os.environ.get("AGY_AT_HOME_BROWSER_PROFILE")
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".config/agy-at-home/browser-profile"


CDP_PORT = int(os.environ.get("AGY_AT_HOME_CDP_PORT", "9226"))
PROFILE = profile_dir()
BROWSER_ARGS = shlex.split(os.environ.get("AGY_AT_HOME_BROWSER_ARGS", ""))
AGENT_BROWSER = shlex.split(os.environ.get("AGY_AT_HOME_AGENT_BROWSER", "agent-browser"))
ARDIA = shlex.split(os.environ.get("AGY_AT_HOME_ARDIA", "ardia"))
ACCOUNT = os.environ.get("AGY_AT_HOME_ACCOUNT", "")
CONNECTOR = os.environ.get("AGY_AT_HOME_CONNECTOR", "AGY at Home")   # the connector's menu item
CONNECTOR_TYPED = "@" + (CONNECTOR.split()[0] if CONNECTOR.split() else CONNECTOR)
MODELS = {
    "deep": "Deeper analysis",
    "fast": "Everyday help",
    "code": "Code & complex work",
    "auto": "Auto",
}
THINKING_LEVELS = {
    "low": "Low",
    "medium": "Medium",
    "high": "High",
}
_NEON_EFFORTS = {f"neon-{k}": k for k in THINKING_LEVELS}
_MODEL_ALIASES = {"neon": "deep", "hydrogen": "fast"}
_CANONICAL_ALIASES = {v: k for k, v in _MODEL_ALIASES.items()}


class BridgeError(RuntimeError):
    exit_code = 1


class PlanError(BridgeError):
    exit_code = 5


class ConnectorError(BridgeError):
    exit_code = 6


class UsageLimitError(BridgeError):
    exit_code = 7


class ServerError(BridgeError):
    exit_code = 8


def _connector_pattern(name: str) -> str:
    words = name.split()
    parts = [r"[\s_-]+".join(re.escape(w) for w in words)] if words else []
    parts.append(r"mcp")
    return "|".join(dict.fromkeys(parts))


_CONN_PAT = _connector_pattern(CONNECTOR)
# Replies when the model has no usable tools in a turn (e.g. connector off, limit, server restart).
NO_TOOLS = re.compile(
    r"tool calls? remaining|no (\S+ ){0,3}tool( call)?s? (are |is )?(available|accessible)"
    r"|(tool execution|tools?\b[^.]{0,80}?) (isn't|is not|aren't|are not) available"
    rf"|(can't|cannot|can not|unable to) (access|reach|use) (the )?(vm|({_CONN_PAT})(.?mcp)?|workspace|project|tools)"
    rf"|don't have access to (a |the )?(vm|{_CONN_PAT}|tools)",
    re.I,
)
USAGE_LIMIT = re.compile(
    r"reached (?:your|the) (?:[\w\s-]{0,30})?limit"
    r"|usage limit"
    r"|limit for\b"
    r"|try again (?:later|tomorrow|at\b|after\b|in\b)"
    r"|switched to\b"
    r"|upgrade to\b",
    re.I,
)
# In the chat reply itself only unmistakable wording counts: a normal answer may say "upgrade to Python 3.12".
REPLY_LIMIT = re.compile(
    r"reached (?:your|the) (?:[\w\s-]{0,30})?limit|usage limit|try again (?:later|tomorrow)", re.I)
STARTUP_GRACE = 600        # a new session may take this long before its first heartbeat
HEARTBEAT_STALE = 300      # an existing session counts as dead after this much silence


CACHE_DIR = Path(os.environ.get("AGY_AT_HOME_CACHE")
                 or Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "agy-at-home").expanduser()
BROWSER_LOG = CACHE_DIR / "browser.log"


def _browser_log() -> int:
    """The browser's stderr log, in our private cache folder; never opened through a symlink."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    return os.open(BROWSER_LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)


BROWSER_CANDIDATES = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "brave-browser",
    "brave",
    "microsoft-edge",
    "microsoft-edge-stable",
    "vivaldi",
    "vivaldi-stable",
)


def browser_binary() -> str | None:
    configured = (os.environ.get("AGY_AT_HOME_BROWSER") or "").strip()
    if configured:
        return shutil.which(os.path.expanduser(configured))
    return next((p for n in BROWSER_CANDIDATES if (p := shutil.which(n))), None)


def installed_browsers() -> list[str]:
    """Return distinct installed Chromium-based browsers in default search order."""
    found: list[str] = []
    seen: set[str] = set()
    for name in BROWSER_CANDIDATES:
        path = shutil.which(name)
        if not path:
            continue
        real = os.path.realpath(path)
        if real in seen:
            continue
        seen.add(real)
        found.append(path)
    return found


def browser_session(project: Path) -> str:
    return "agyh-" + hashlib.sha1(str(Path(project).resolve()).encode()).hexdigest()[:8]


def log(msg: str) -> None:
    print(f"[agy-at-home {time.strftime('%H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


# ---------------------------------------------------------------- files under <project>/.agy-at-home
# The model can write to the project, so it can plant symlinks in .agy-at-home. This command runs
# outside the server's sandbox, so it never follows one: every file is opened through folder
# descriptors with O_NOFOLLOW. Otherwise a planted answers/qN.md -> ~/.config/autostart/x.desktop
# would make the chat-reply fallback below write the model's text to a file that runs at next login.


def _dir(project: Path, *parts: str, create: bool = False) -> int:
    fd = os.open(project, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for part in parts:
            if create:
                try:
                    os.mkdir(part, 0o755, dir_fd=fd)
                except FileExistsError:
                    pass
            try:
                nfd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            except OSError as e:
                if e.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise RuntimeError(f"{project / Path(*parts)} must be a plain folder, not a symlink or file; "
                                       "remove it and try again") from e
                raise
            os.close(fd)
            fd = nfd
        return fd
    except BaseException:
        os.close(fd)
        raise


def read_in(project: Path, rel: str) -> str | None:
    """Text of project/rel, or None if it doesn't exist."""
    *dirs, name = rel.split("/")
    try:
        dfd = _dir(project, *dirs)
    except FileNotFoundError:
        return None
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dfd)
    except FileNotFoundError:
        return None
    except OSError as e:
        raise RuntimeError(f"can't read {project / rel}: {e.strerror} (a symlink there isn't followed)") from e
    finally:
        os.close(dfd)
    with open(fd, encoding="utf-8", errors="replace") as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise RuntimeError(f"{project / rel} is not a regular file")
        os.set_blocking(fd, True)
        return f.read()


def write_in(project: Path, rel: str, text: str) -> None:
    """Atomically replace project/rel (a symlink in its place is replaced, not followed)."""
    *dirs, name = rel.split("/")
    dfd = _dir(project, *dirs, create=True)
    try:
        tmp = f".{name}.{os.getpid()}.tmp"
        try:
            os.unlink(tmp, dir_fd=dfd)
        except FileNotFoundError:
            pass
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644, dir_fd=dfd)
        with open(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
    finally:
        os.close(dfd)


def unlink_in(project: Path, rel: str) -> None:
    *dirs, name = rel.split("/")
    dfd = _dir(project, *dirs)
    try:
        os.unlink(name, dir_fd=dfd)
    finally:
        os.close(dfd)


def list_in(project: Path, rel: str) -> list[str]:
    dfd = _dir(project, *rel.split("/"))
    try:
        return os.listdir(dfd)
    finally:
        os.close(dfd)


@contextmanager
def locked(project: Path):
    dfd = _dir(project, STATE_FOLDER, create=True)
    try:
        fd = os.open(".bridge.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644, dir_fd=dfd)
    finally:
        os.close(dfd)
    with open(fd, "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def load(project: Path) -> dict:
    try:
        return json.loads(read_in(project, f"{STATE_FOLDER}/bridge.json") or "{}")
    except ValueError:
        return {}


def save(project: Path, st: dict) -> None:
    write_in(project, f"{STATE_FOLDER}/bridge.json", json.dumps(st, indent=1))


def alive(s: dict, now: float) -> bool:
    if not s or now >= s.get("deadline", 0) - 45:
        return False
    if s.get("heartbeat"):
        return now - s["heartbeat"] < HEARTBEAT_STALE
    return now - s.get("started", 0) < STARTUP_GRACE


# ---------------------------------------------------------------- browser


def driver() -> str:
    """The page driver: AGY_AT_HOME_DRIVER, read each time so `browser use` takes effect at once."""
    return (os.environ.get("AGY_AT_HOME_DRIVER") or "agent-browser").strip().lower()


def using_ardia() -> bool:
    return driver() == "ardia"


def _ardia_port_mode() -> bool:
    """`ardia --port N` drives a plain DevTools port instead of the Ardia app (Ardia's testing mode)."""
    return any(a == "--port" or a.startswith("--port=") for a in ARDIA)


def ardia_data_dir(env: "dict[str, str] | None" = None) -> str | None:
    """The folder with ArdiaControl.json, which `ardia browse` needs to reach the running Ardia.
    On Linux, Ardia writes it into its Chromium folder while `ardia browse` looks in ~/.config/ardia,
    so find it rather than rely on the CLI's default."""
    env = os.environ if env is None else env
    for raw in (env.get("AGY_AT_HOME_ARDIA_DATA_DIR"), env.get("ARDIA_DATA_DIR")):
        if raw and raw.strip():
            return str(Path(raw.strip()).expanduser())
    data = Path(env.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    conf = Path(env.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    for d in (data / "ardia-gpui/Chromium", conf / "ardia", data / "ardia-gpui",
              Path.home() / "Library/Application Support/Ardia"):
        if (d / "ArdiaControl.json").is_file():
            return str(d)
    return None


def ardia_browse_base(session: str) -> list[str]:
    cmd = [*ARDIA, "browse"]
    if not _ardia_port_mode():
        dd = ardia_data_dir()
        if dd:
            cmd += ["--data-dir", dd]
    return cmd + ["--session", session]


def ardia_app() -> str | None:
    """The Ardia app launcher (not the `ardia` CLI, which never starts a browser)."""
    configured = (os.environ.get("AGY_AT_HOME_BROWSER") or "").strip()
    cands = [configured] if configured else []
    running = _ardia_exe()                  # Ardia installed under another prefix: its own launcher
    if running:
        cands.append(os.path.join(os.path.dirname(running), "ardia-launch"))
    cands += ["/usr/lib/ardia/ardia-launch", "/opt/ardia/lib/ardia/ardia-launch", "/usr/bin/ardia",
              "/usr/local/bin/ardia", "/opt/ardia/bin/ardia"]
    for c in cands:
        path = shutil.which(os.path.expanduser(c))
        if path and is_ardia_app(path):
            return path
    return None


def is_ardia_app(path: str) -> bool:
    """Ardia's launcher: lib/ardia/ardia-launch, or the bin/ardia script that execs it."""
    real = os.path.realpath(path)
    if os.path.basename(real) == "ardia-launch" or real.endswith("/lib/ardia/ardia"):
        return True
    try:
        with open(real, "rb") as f:
            head = f.read(4096)
    except OSError:
        return False
    return head.startswith(b"#!") and b"ardia-launch" in head


def ardia_up() -> tuple[bool, str]:
    """(reachable, message): whether the ardia command can control a running Ardia."""
    if _ardia_port_mode():
        return True, ""
    try:
        r = subprocess.run([*ARDIA, "windows", "--json"], capture_output=True, text=True, timeout=30,
                           cwd="/tmp", env=_env())
    except FileNotFoundError:
        return False, f"{ARDIA[0]} not found (install Ardia and turn on Settings > Plugins > Command Line)"
    except subprocess.TimeoutExpired:
        return False, "Ardia didn't answer (if it asks whether the ardia command may control it, allow it)"
    return r.returncode == 0, (r.stderr or r.stdout).strip()


def _strip_untrusted(text: str) -> str:
    """`ardia browse` wraps page content in <<<UNTRUSTED_PAGE_CONTENT ...>>> marker lines."""
    return "\n".join(l for l in text.splitlines() if not re.match(r"\s*<<<(END_)?UNTRUSTED_PAGE_CONTENT\b", l))


class Browser:
    def __init__(self, project: Path | None = None, *, session: str | None = None):
        sess = session or browser_session(project if project is not None else Path.cwd())
        self.ardia = using_ardia()
        self.name = "ardia browse" if self.ardia else "agent-browser"
        if self.ardia:
            self.base = ardia_browse_base(sess)
        else:
            self.base = AGENT_BROWSER + ["--session", sess, "--cdp", str(CDP_PORT), "--pin-tab"]

    def run(self, *args: str, check: bool = True, timeout: int = 60) -> str:
        argv = list(args)
        if self.ardia and len(argv) == 3 and argv[0] == "type":
            # Ardia's `type` puts the text in without the key events Gemini's @ menu listens for (and
            # repeated it); `keyboard type` sends real keystrokes to the focused element.
            self.run("focus", argv[1], check=check, timeout=timeout)
            argv = ["keyboard", "type", argv[2]]
        if self.ardia:
            # Ardia's snapshot answers "no changes since your snapshot" or trims it to the main
            # content unless --full; actions report what changed unless --no-changes.
            if argv and argv[0] == "snapshot" and "--full" not in argv:
                argv.append("--full")
            if argv and argv[0] not in ("snapshot", "eval", "--json", "get", "tab", "close", "wait"):
                argv.append("--no-changes")
        r = self._exec(argv, timeout)
        # While Gemini's scripts keep a tab busy, Ardia gives up on it after 3 s (page_busy) without
        # acting, so the command is safe to repeat. `tab new` is left to open_tab, which checks first.
        tries = 0
        while self.ardia and r.returncode != 0 and "page_busy" in (r.stderr + r.stdout) \
                and argv[:2] != ["tab", "new"] and tries < 10:
            tries += 1
            time.sleep(2)
            r = self._exec(argv, timeout)
        if check and r.returncode != 0:
            raise RuntimeError(f"{self.name} {' '.join(args[:2])}: {(r.stderr or r.stdout).strip()}")
        out = r.stdout.strip()
        return _strip_untrusted(out) if self.ardia else out

    def _exec(self, argv: list[str], timeout: int) -> subprocess.CompletedProcess:
        read_only = (argv[:1] in (["snapshot"], ["eval"], ["get"]) or argv[:2] in (["--json", "eval"], ["--json", "tab"]))
        for attempt in range(2 if self.ardia and read_only else 1):
            try:
                return subprocess.run(self.base + argv, capture_output=True, text=True, timeout=timeout,
                                      cwd="/tmp", env=_env())
            except subprocess.TimeoutExpired:
                # With several Gemini tabs generating at once, Ardia can be slow to answer for a while;
                # a read can simply be asked again.
                if self.ardia and read_only and attempt == 0:
                    log(f"{self.name} {' '.join(argv[:2])} took over {timeout}s; trying once more")
                    continue
                raise RuntimeError(f"{self.name} {' '.join(argv[:2])}: no answer in {timeout}s") from None
        raise AssertionError("unreachable")

    def wait_fn(self, js: str, timeout_ms: int) -> None:
        # A freshly opened or navigating tab briefly has no JS context; retry through that.
        end = time.time() + timeout_ms / 1000
        while True:
            left = int((end - time.time()) * 1000)
            r = subprocess.run(self.base + ["wait", "--fn", js, "--timeout", str(max(left, 1000))],
                               capture_output=True, text=True, timeout=left / 1000 + 30, cwd="/tmp", env=_env())
            if r.returncode == 0:
                return
            err = (r.stderr or r.stdout).strip()
            if "execution context" not in err or time.time() >= end:
                raise RuntimeError(f"{self.name} wait --fn: {err}")
            time.sleep(1)

    def eval(self, js: str):
        if self.ardia:
            # Text output wraps page values in untrusted-content markers; --json gives the value itself.
            out = self.run("--json", "eval", js, check=False)
            try:
                res = json.loads(out)
            except ValueError:
                return None
            data = res.get("data") if isinstance(res, dict) and res.get("success") else None
            return data.get("result") if isinstance(data, dict) else None
        out = self.run("eval", js, check=False)
        try:
            return json.loads(out)
        except ValueError:
            return None

    def open_tab(self, url: str) -> None:
        """A new tab for this session (agent-browser: the pinned tab; Ardia: a tab of its own). Ardia opens
        session tabs in the background unless --show, and Gemini leaves out its top bar (with the mode
        picker) until the tab has been shown."""
        if not self.ardia:
            self.run("tab", "new", url)
            return
        if _ardia_port_mode():
            self.run("tab", "new", "--show", url)
            return
        # `tab new --show` waits for the window manager to confirm the switch, which some desktops
        # (Xvfb without one) never do, and a busy Gemini page can make it fail without a tab. So open
        # the tab in the background, then switch to it through Ardia's own control socket.
        for attempt in range(2):
            try:
                self.run("tab", "new", url)
                break
            except RuntimeError as e:
                # A busy page (Gemini still loading, often while another chat loads too) can make the
                # command give up while the tab is still on its way: look for it before trying again.
                if "page_busy" not in str(e):
                    raise
                if self._wait_own_tab(10):
                    break
                if attempt:
                    raise
        for _ in range(8):                       # the app reports a new tab a moment later
            if self._ardia_activate():
                return
            time.sleep(1)
        log("couldn't switch Ardia to the chat tab; Gemini may hide its mode picker until it's shown")

    def _wait_own_tab(self, seconds: int) -> bool:
        for _ in range(seconds):
            if self._own_tabs():
                return True
            time.sleep(1)
        return False

    def _own_tabs(self) -> list[dict]:
        try:
            listed = json.loads(self.run("--json", "tab", "list", check=False) or "{}")
        except ValueError:
            return []
        return [t for t in (listed.get("data") or {}).get("tabs", []) if t.get("openedBySession")]

    def _ardia_activate(self) -> bool:
        try:
            mine = self._own_tabs()
            targets = [t.get("targetId") for t in mine if t.get("targetId")]
            urls = [t.get("url") for t in mine if t.get("url")]
            r = subprocess.run([*ARDIA, "windows", "--json"], capture_output=True, text=True, timeout=30,
                               cwd="/tmp", env=_env())
            windows = json.loads(r.stdout or "[]")
        except (ValueError, OSError, subprocess.SubprocessError):
            return False
        tabs = [t for w in windows if isinstance(w, dict) for t in w.get("tabs", [])]
        ids = [t.get("id") for t in tabs if t.get("targetId") and t.get("targetId") in targets]
        if not ids:
            # The app reports no target for a tab that was never shown: match the session tab's URL
            # (newest last). Switching to the wrong tab only changes what's on screen.
            ids = [t.get("id") for t in tabs if not t.get("targetId") and t.get("url") in urls and not t.get("active")]
        if not ids:
            return False
        r = subprocess.run([*ARDIA, "call", "activate_tab", "-p", f"tab={ids[-1]}"], capture_output=True,
                           text=True, timeout=30, cwd="/tmp", env=_env())
        return r.returncode == 0

    def close_tabs(self) -> None:
        """Close the tab(s) this session opened, never anyone else's."""
        if self.ardia:
            self.run("close", check=False)
        else:
            self.run("tab", "close", check=False)

    def try_ref(self, pattern: str, tries: int = 2, delay: float = 0.5) -> str | None:
        for i in range(tries):
            m = re.search(pattern + r'[^\n]*?\bref=(e\d+)', self.run("snapshot", "-i"))
            if m:
                return "@" + m.group(1)
            if i + 1 < tries:
                time.sleep(delay)
        return None

    def ref(self, pattern: str, tries: int = 10) -> str:
        found = self.try_ref(pattern, tries=tries, delay=1.0)
        if found:
            return found
        raise RuntimeError(f"couldn't find {pattern!r} on the page")

    def generating(self) -> bool:
        return bool(self.eval('!!document.querySelector("button[aria-label*=\\"Stop\\"]")'))

    def allow_prompts(self) -> bool:
        # The web app asks before using a connector tool it hasn't been allowed to use, which ends
        # the turn until someone answers. Allow that one use so the session keeps going.
        return bool(self.eval('(()=>{const b=[...document.querySelectorAll("button")].filter(b=>b.innerText.trim()=="Allow once"&&!b.disabled).pop();'
                  'if(b){b.click();return true}return false})()'))

    def last_reply(self) -> str:
        return self.eval('[...document.querySelectorAll("message-content")].pop()?.innerText || ""') or ""

    def page_banners(self) -> list[str]:
        res = self.eval(
            '[...document.querySelectorAll(\'[role="alert"],[role="status"],.mat-mdc-snack-bar-container,'
            '.mdc-snackbar,[class*="toast"],[class*="banner"],[class*="limit"]\')]'
            '.filter(el=>{if(el.closest("header,nav"))return false;'
            'const r=el.getBoundingClientRect(),s=getComputedStyle(el);'
            'return r.width>0&&r.height>0&&s.visibility!=="hidden"&&s.display!=="none";})'
            '.map(el=>(el.innerText||"").trim()).filter(Boolean)'
        )
        return [str(x) for x in res] if isinstance(res, list) else []


def _env() -> dict:
    env = dict(os.environ)
    if os.environ.get("AGY_AT_HOME_STRIP_PROXY") == "1":
        env = {k: v for k, v in env.items() if k.lower() not in ("http_proxy", "https_proxy", "all_proxy")}
    if os.environ.get("AGY_AT_HOME_DISPLAY"):
        env.setdefault("DISPLAY", os.environ["AGY_AT_HOME_DISPLAY"])
    return env


def cdp_up() -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        opener.open(f"http://127.0.0.1:{CDP_PORT}/json/version", timeout=2)
        return True
    except OSError:
        return False


def ensure_browser() -> None:
    if using_ardia():
        return ensure_ardia()
    if cdp_up():
        return
    binary = browser_binary()
    if not binary:
        configured = (os.environ.get("AGY_AT_HOME_BROWSER") or "").strip()
        if configured:
            raise RuntimeError(f"configured browser {configured!r} (AGY_AT_HOME_BROWSER) was not found")
        raise RuntimeError("no browser executable found (set AGY_AT_HOME_BROWSER to a Chrome/Chromium binary)")
    log("starting browser")
    prof = profile_dir()
    prof.mkdir(parents=True, exist_ok=True)
    err = _browser_log()
    try:
        subprocess.Popen([binary, f"--user-data-dir={prof}", "--profile-directory=Default",
                          "--remote-debugging-address=127.0.0.1", f"--remote-debugging-port={CDP_PORT}",
                          *BROWSER_ARGS, "about:blank"], env=_env(), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=err, start_new_session=True)
    finally:
        os.close(err)
    for _ in range(30):
        if cdp_up():
            return
        time.sleep(1)
    raise RuntimeError("Browser didn't come up on the debugging port (see AGY_AT_HOME_BROWSER, "
                       f"AGY_AT_HOME_BROWSER_ARGS, AGY_AT_HOME_DISPLAY; log: {BROWSER_LOG})")


def ensure_ardia() -> None:
    """Make sure a running Ardia lets the ardia command control it, starting the app if needed."""
    ok, msg = ardia_up()
    if ok:
        return
    if "control" in msg.lower() and "off" in msg.lower() and _ardia_running():
        raise RuntimeError('Ardia is running but "Let the ardia command control Ardia" is off: turn on '
                           "Settings > Plugins > Command Line in Ardia")
    if not _ardia_running():
        app = ardia_app()
        if not app:
            raise RuntimeError("Ardia isn't running and its app wasn't found (set AGY_AT_HOME_BROWSER to "
                               "Ardia's launcher, e.g. /usr/bin/ardia, or start Ardia yourself)")
        log("starting Ardia")
        err = _browser_log()
        try:
            subprocess.Popen([app], env=_env(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=err, start_new_session=True, cwd=str(Path.home()))
        finally:
            os.close(err)
    for _ in range(45):
        ok, msg = ardia_up()
        if ok:
            return
        time.sleep(1)
    raise RuntimeError(f"couldn't reach Ardia through the ardia command: {msg or 'no answer'} "
                       '(turn on Settings > Plugins > Command Line, and allow the ardia command when Ardia asks)')


def _ardia_exe() -> str | None:
    """The running Ardia browser's executable (…/lib/ardia/ardia), if Ardia is running."""
    try:
        procs = list(Path("/proc").iterdir())
    except OSError:
        return None
    for entry in procs:
        if not entry.name.isdigit():
            continue
        try:
            exe = os.path.realpath(entry / "exe")
        except OSError:
            continue
        if exe.endswith("/lib/ardia/ardia"):
            return exe
    return None


def _ardia_running() -> bool:
    return _ardia_exe() is not None
    for entry in procs:
        if not entry.name.isdigit():
            continue
        try:
            exe = os.path.realpath(entry / "exe")
        except OSError:
            continue
        if exe.endswith("/lib/ardia/ardia"):
            return True
    return False


class OutsideSandboxError(BridgeError):
    exit_code = 2


def model_project_path(project: Path) -> str:
    """The project path as the model sees it (a sandboxed server shows its folder as /workspace)."""
    cfg = _config()
    shown = cfg.to_model_path(str(project))
    if shown is None:
        raise OutsideSandboxError(
            f"{project} is outside the folder the MCP server shares with the model ({cfg.sandbox_root()}), "
            "so the model can't see it. Use a folder inside it, or switch the server to full access.")
    return shown


def prompt_text(project: Path, qid: str, question: str, window: int) -> str:
    project = model_project_path(project)
    return f""" You're being consulted by another coding agent (Claude Code or similar) through files. The project it's asking about is on this computer at:
{project}

Use {CONNECTOR}'s tools (list_files, read_file, search, run_command) to look at that project as much as you need to answer well. Check the actual code instead of guessing. Your tool calls are limited, so batch where you can: one run_command can run several commands at once (for example git status, git diff and cat of a few files).

=== Question {qid} ===
{question}
=== End of question ===

How to reply (important):
1. The other agent can't see this chat, only what you hand in. When your answer is ready, hand it in with run_command: pipe your complete Markdown answer into the command `agy-at-home-inbox answer {project} {qid}` (a quoted heredoc with the delimiter END_OF_ANSWER works well).
""" + (f"""2. That's the only question in this session. After handing in, reply in this chat with one short line and stop. Don't change project files unless the question explicitly asks you to, and leave the {STATE_FOLDER} folder alone.""" if window <= 0 else f"""2. That command saves the answer, then waits up to 90 seconds for a follow-up question and prints one of: QUESTION (research it and hand in the answer the same way, using the new question id), NO_QUESTION (run `agy-at-home-inbox wait {project}` with run_command to keep waiting), or SESSION_OVER (stop and reply in this chat with one short line).
3. Keep this going for about {window} minutes, until SESSION_OVER. Don't reply in this chat between questions. Don't change project files unless a question explicitly asks you to, and leave the {STATE_FOLDER} folder alone.""")


def chat_url(account: str) -> str:
    # authuser=<email> makes Google pick that signed-in account (it redirects to /u/<n>/app).
    if not account:
        return "https://gemini.google.com/app"
    return "https://gemini.google.com/app?authuser=" + urllib.parse.quote(account)


def _config():
    try:
        from agy_at_home import config
    except ImportError:
        root = str(Path(__file__).resolve().parent.parent)
        if root not in sys.path:
            sys.path.insert(0, root)
        from agy_at_home import config
    return config


def _server_install() -> dict:
    return _config().server_install()


def _http_health_ok(url: str, timeout: float, *, use_proxy: bool) -> bool:
    opener = (
        urllib.request.build_opener()
        if use_proxy
        else urllib.request.build_opener(urllib.request.ProxyHandler({}))
    )
    try:
        # A named user agent: Cloudflare's bot protection answers 403 to the default "Python-urllib"
        req = urllib.request.Request(url, headers={"User-Agent": "agy-at-home"})
        with opener.open(req, timeout=timeout) as resp:
            return 200 <= getattr(resp, "status", 200) < 400
    except (OSError, ValueError):
        return False


def check_mcp_server() -> None:
    if os.environ.get("AGY_AT_HOME_SKIP_SERVER_CHECK") == "1":
        return
    info = _server_install()
    env_map = info.get("env") or {}
    port = (env_map.get("PORT") or "8791").strip() or "8791"
    public_url = (env_map.get("PUBLIC_URL") or "").strip().rstrip("/")

    t0 = time.monotonic()
    local_url = f"http://127.0.0.1:{port}/health"
    if not _http_health_ok(local_url, timeout=3.0, use_proxy=False):
        raise ServerError(
            f'The MCP server isn\'t running ({local_url}). Start it with "agy-at-home server start".'
        )

    if not public_url:
        pass   # no public URL known (server run by hand); only the local check applies
        return

    remaining = max(1.0, min(5.0, 6.0 - (time.monotonic() - t0)))
    use_proxy = os.environ.get("AGY_AT_HOME_STRIP_PROXY") != "1"
    if not _http_health_ok(f"{public_url}/health", timeout=remaining, use_proxy=use_proxy):
        raise ServerError(
            f'The server is running but {public_url} doesn\'t reach it; '
            'check the tunnel ("agy-at-home server status").'
        )


def _read_picker_mode(snap: str) -> str:
    m = re.search(r'button "(?:Open mode picker, currently |Selected model: )([^"]+)"', snap)
    return m.group(1).strip() if m else ""


def _mode_matches(current: str, want: str, alias: str | None = None) -> bool:
    if not current:
        return False
    cur = current.lower()
    return cur == want.lower() or (alias is not None and (cur == alias.lower() or cur.endswith(" " + alias.lower())))


def _visible_dialog(br: Browser) -> dict | None:
    res = br.eval(
        '(()=>{const ds=[...document.querySelectorAll(\'[role="dialog"],[aria-modal="true"]\')].filter(el=>{'
        'const r=el.getBoundingClientRect(),s=getComputedStyle(el);'
        'return r.width>0&&r.height>0&&s.visibility!=="hidden"&&s.display!=="none"&&s.opacity!=="0";});'
        'if(!ds.length)return null;const d=ds[ds.length-1];'
        'const h=d.querySelector(\'h1,h2,h3,[role="heading"]\');'
        'return {heading:(h?.innerText||"").trim(),text:(d.innerText||"").trim()};})()'
    )
    return res if isinstance(res, dict) else None


def _detect_upgrade_modal(snap: str, dialog: dict | None = None) -> tuple[bool, str | None]:
    not_now = re.search(r'button "Not now"[^\n]*?\bref=(e\d+)', snap, re.I)
    not_now_ref = "@" + not_now.group(1) if not_now else None
    snap_unlock = bool(re.search(r'heading "Unlock\b[^"]*"', snap, re.I))
    snap_pair = bool(re.search(r'button "Upgrade\b[^"]*"', snap, re.I)) and bool(not_now)
    dlg_unlock = False
    if dialog:
        h = (dialog.get("heading") or "").strip()
        t = (dialog.get("text") or "").strip()
        dlg_unlock = bool(re.match(r"^Unlock\b", h, re.I)) or (
            bool(re.search(r"\bUpgrade\b", t, re.I)) and bool(re.search(r"\bNot now\b", t, re.I))
        )
    return (snap_unlock or snap_pair or dlg_unlock), not_now_ref


def _dismiss_upgrade_modal(br: Browser, not_now_ref: str | None = None) -> None:
    if not_now_ref:
        br.run("click", not_now_ref, check=False)
    else:
        clicked = br.eval(
            '(()=>{const b=[...document.querySelectorAll("button")]'
            '.find(b=>/^not now$/i.test((b.innerText||"").trim())&&!b.disabled);'
            'if(b){b.click();return true;}return false;})()'
        )
        if not clicked:
            br.run("press", "Escape", check=False)
    br.run("wait", "400", check=False)


def _find_in_snap(snap: str, pattern: str) -> str | None:
    m = re.search(pattern + r'[^\n]*?\bref=(e\d+)', snap)
    return "@" + m.group(1) if m else None


def _ref_with_snap(br: Browser, pattern: str, tries: int = 10, delay: float = 0.5) -> tuple[str, str]:
    for i in range(tries):
        snap = br.run("snapshot", "-i")
        ref = _find_in_snap(snap, pattern)
        if ref:
            return ref, snap
        if i + 1 < tries:
            time.sleep(delay)
    raise RuntimeError(f"couldn't find {pattern!r} on the page")


def _select_mode(br: Browser, want: str, alias: str | None = None) -> tuple[bool, str, bool]:
    """Select `want` in the mode picker. Returns (matched, final_mode, asked_upgrade)."""
    picker_pat = r'button "(?:Open mode picker|Selected model:)'
    picker_ref, snap = _ref_with_snap(br, picker_pat, tries=10, delay=0.5)
    br._last_snap = snap
    current = _read_picker_mode(snap)
    if _mode_matches(current, want, alias):
        return True, current, False

    br.run("click", picker_ref)
    # The picker button shows the model's name once a mode is picked on paid accounts ("Gemini Neon"),
    # and the menu item carries it after the mode label ("Deeper analysis 4 Neon"): accept either.
    menu_pat = re.compile(rf'menuitemradio "(?:Selected )?{re.escape(want)}\b([^"]*)"[^\n]*?\bref=(e\d+)', re.I)
    item = None
    for _ in range(6):
        time.sleep(0.15)
        menu_snap = br.run("snapshot", "-i")
        item = menu_pat.search(menu_snap)
        if item or re.search(r"\bmenuitemradio\b", menu_snap):
            break
    codename = item.group(1).split()[-1] if item and item.group(1).split() else None
    if codename and codename.lower() != want.lower():
        alias = codename
    try:
        if item:   # the menu item itself; "find text" can hit another element with the same words
            br.run("click", "@" + item.group(2))
        else:
            br.run("find", "text", want, "click")
    except RuntimeError:
        br.run("press", "Escape", check=False)
        return False, current, False

    time.sleep(0.15)
    for i in range(10):
        snap = br.run("snapshot", "-i")
        br._last_snap = snap
        menu_open = bool(re.search(r"\bmenuitemradio\b", snap))
        picked = _read_picker_mode(snap)
        snap_upgrade, _ = _detect_upgrade_modal(snap, None)
        # The label updates a moment after the menu closes: return right away once it matches.
        if not snap_upgrade and not menu_open and picked and _mode_matches(picked, want, alias):
            return True, picked, False
        dlg = _visible_dialog(br)
        is_upgrade, not_now_ref = _detect_upgrade_modal(snap, dlg)
        if is_upgrade:
            _dismiss_upgrade_modal(br, not_now_ref)
            after_snap = br.run("snapshot", "-i", check=False)
            br._last_snap = after_snap
            after = _read_picker_mode(after_snap)
            return False, after or current, True
        if i < 9:
            time.sleep(0.25)

    picked = _read_picker_mode(snap)
    return _mode_matches(picked, want, alias), picked or current, False


def _select_thinking_level(br: Browser, level: str) -> str | None:
    """Select Low/Medium/High in Gemini's Thinking level submenu.

    Returns the updated mode picker label if changed/verified, or None when the
    current model/account does not expose a Thinking level submenu.
    """
    display = THINKING_LEVELS.get((level or "").strip().lower())
    if not display:
        return None
    picker_btn = br.try_ref(r'button "(?:Open mode picker|Selected model:)', tries=2, delay=0.3)
    if not picker_btn:
        log("thinking: mode picker not found; leaving default")
        return None

    br.run("click", picker_btn)
    thinking_item = None
    for attempt in range(4):
        br.run("wait", "400" if attempt == 0 else "250")
        menu_snap = br.run("snapshot", "-i")
        thinking_item = re.search(r'menuitem "Thinking level[^"]*"[^\n]*?\bref=(e\d+)', menu_snap, re.I)
        if thinking_item or re.search(r"\bmenuitemradio\b", menu_snap):
            break
    if not thinking_item:
        br.run("press", "Escape", check=False)
        br.run("wait", "200", check=False)
        log(f"thinking: Thinking level menu not available for current mode (requested {display})")
        return None

    br.run("click", "@" + thinking_item.group(1))
    radio_match = None
    radio_line = ""
    for attempt in range(4):
        br.run("wait", "400" if attempt == 0 else "250")
        sub_snap = br.run("snapshot", "-i")
        for line in sub_snap.splitlines():
            m = re.search(rf'menuitemradio "(?:Selected )?{re.escape(display)}\b[^"]*"[^\n]*?\bref=(e\d+)', line, re.I)
            if m:
                radio_match = m
                radio_line = line
                break
        if radio_match:
            break

    if not radio_match:
        for _ in range(2):
            br.run("press", "Escape", check=False)
        log(f"thinking: option {display!r} not found in Thinking level submenu")
        return None

    already_selected = bool(re.search(r'menuitemradio "Selected |\[checked\]', radio_line, re.I))
    if already_selected:
        for _ in range(2):
            br.run("press", "Escape", check=False)
        br.run("wait", "200", check=False)
        log(f"thinking: {display} (already selected)")
    else:
        br.run("click", "@" + radio_match.group(1))
        br.run("wait", "600")
        # Close menu if Gemini kept the parent menu open after picking a submenu radio item.
        after_snap = br.run("snapshot", "-i", check=False)
        if re.search(r"\bmenuitem(?:radio)?\b", after_snap):
            for _ in range(2):
                br.run("press", "Escape", check=False)
            br.run("wait", "200", check=False)
        log(f"thinking: {display}")

    final_label = _read_picker_mode(br.run("snapshot", "-i", check=False))
    return final_label or None


def extract_limit_message(*texts: str, reply: str = "") -> str | None:
    """Return Gemini's own limit sentence(s) from banners/toasts (`texts`) or a short `reply`, or None."""
    if reply and len(reply) < 400 and REPLY_LIMIT.search(reply):
        texts = (*texts, reply)
    for raw in texts:
        if not raw:
            continue
        matches: list[str] = []
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            for part in re.split(r"(?<=[.!?])\s+", line):
                part = part.strip()
                if part and USAGE_LIMIT.search(part):
                    matches.append(part)
        if matches:
            return " ".join(matches[:2])[:240]
    return None


_PICKED_LABEL: str | None = None   # the picker's label right after start_chat() chose the mode


def _warn_if_mode_switched(br: Browser, model: str) -> None:
    """Compare against the label we saw when we picked the mode (on paid accounts that's the model's
    name, e.g. "Gemini Neon", not the mode's), so only a real switch is reported."""
    if not _PICKED_LABEL:
        return
    try:
        current = _read_picker_mode(br.run("snapshot", "-i", check=False))
        if current and current.lower() != _PICKED_LABEL.lower():
            log(f"Gemini switched this chat to {current}")
    except Exception:
        pass


_SIGNED_OUT_JS = ('location.hostname === "accounts.google.com" || '
                  '[...document.querySelectorAll("a,button")].some(e => /^sign in$/i.test((e.innerText || "").trim()))')


class SignedOutError(BridgeError):
    exit_code = 1


def check_account(br: Browser, account: str) -> str:
    """Return the email of the Google account the Gemini page shows. Read on every new chat, so a
    switch to another account (or a sign-out) is noticed right away."""
    js = ('[...document.querySelectorAll("a[aria-label^=\\"Google Account\\"]")]'
          '.map(a=>a.getAttribute("aria-label")).join(" ")')
    shown = ""
    for i in range(40):        # the account chip renders a moment after the editor
        shown = br.eval(js) or ""
        if shown:
            break
        if i >= 8 and i % 4 == 0 and br.eval(_SIGNED_OUT_JS):
            raise SignedOutError(
                "No Google account is signed in to the bridge browser. Run `agy-at-home browser open`, "
                "sign in at gemini.google.com, then try again.")
        time.sleep(0.25)
    email_m = re.search(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", shown)
    shown_email = email_m.group(0) if email_m else shown.strip()
    if not account:
        log(f"account: {shown.strip() or 'unknown'} (set AGY_AT_HOME_ACCOUNT to pin one)")
        return shown_email
    if account.lower() not in shown.lower():
        if shown_email:
            raise RuntimeError(
                f"The bridge browser is signed in as {shown_email}, but AGY at Home is set to use {account} "
                f"(AGY_AT_HOME_ACCOUNT). To use {shown_email}, run: agy-at-home account use {shown_email}  "
                f"To keep {account}, run `agy-at-home browser open` and sign it in again.")
        raise RuntimeError(f"Couldn't see which Google account Gemini opened (expected {account}). "
                           "Run `agy-at-home browser open` and check that it's signed in.")
    return shown_email or account


def detect_signed_in_account(session: str = "agyh-setup") -> str | None:
    """Read the signed-in Google account email from the current Gemini tab (no new tab, no clicks)."""
    br = Browser(session=session)
    if br.ardia:
        # An Ardia session never uses the tab you're looking at until it's picked (read only here).
        br.run("tab", "active", check=False)
    js = ('location.hostname === "accounts.google.com" ? "__SIGNIN__" : '
          '[...document.querySelectorAll("a[aria-label^=\\"Google Account\\"]")]'
          '.map(a=>a.getAttribute("aria-label")).join(" ")')
    for attempt in range(5):
        try:
            shown = br.eval(js) or ""
        except Exception:
            return None
        if shown == "__SIGNIN__":
            return None
        if shown:
            m = re.search(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", str(shown))
            if m:
                return m.group(0)
        if attempt < 4:
            time.sleep(1)
    return None


_EDITOR_READY_SELECTOR = (
    '.ql-editor,'
    '[role="textbox"][aria-label="Ask Gemini"],'
    '[role="textbox"][aria-label="Enter a prompt for Gemini"],'
    '[role="textbox"][aria-label="Describe a task"],'
    '[role="textbox"][aria-label="Describe task"]'
)
_EDITOR_READY_JS = (
    f'!!document.querySelector({json.dumps(_EDITOR_READY_SELECTOR)}) || '
    'location.hostname === "accounts.google.com"'
)
_PROMPT_BOX_PATTERN = r'textbox "(?:Enter a prompt for Gemini|Ask Gemini|Describe (?:a )?task)"'
_SEND_BUTTON_PATTERN = r'button "Send(?: message)?"(?!.*\[disabled\])'
_MAX_PASTE_JS_BYTES = 60_000
_RESOLVE_EDITOR_JS = (
    "let el=document.activeElement;"
    "if(!el||(!el.isContentEditable&&el.tagName!=='TEXTAREA')){"
    f"el=document.querySelector({json.dumps(_EDITOR_READY_SELECTOR)})||"
    "document.querySelector('[contenteditable=\"true\"],textarea');"
    "if(!el)return false;"
    "el.focus();"
    "if(el.isContentEditable){"
    "const r=document.createRange();r.selectNodeContents(el);r.collapse(false);"
    "const s=window.getSelection();if(s){s.removeAllRanges();s.addRange(r);}"
    "}else if(typeof el.selectionStart==='number'){"
    "el.selectionStart=el.selectionEnd=(el.value||'').length;"
    "}"
    "}"
)


def _js_string(text: str) -> str:
    """Serialize a Python string as a JS string literal (UTF-8 safe, no raw U+2028/U+2029)."""
    return json.dumps(text, ensure_ascii=False).replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def _paste_js(text: str) -> str:
    return (
        "(()=>{"
        + _RESOLVE_EDITOR_JS
        + f"const dt=new DataTransfer();dt.setData('text/plain',{_js_string(text)});"
        + "el.dispatchEvent(new ClipboardEvent('paste',{clipboardData:dt,bubbles:true,cancelable:true}));"
        + "return true;})()"
    )


def _exec_insert_js(text: str) -> str:
    return (
        "(()=>{"
        + _RESOLVE_EDITOR_JS
        + f"return !!document.execCommand('insertText',false,{_js_string(text)});"
        + "})()"
    )


def _prompt_markers(text: str, qid: str) -> tuple[list[str], str]:
    lines = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
    starts: list[str] = []
    if lines:
        starts.append(lines[0][:40])
    q_header = f"=== Question {qid} ==="
    if q_header in text and q_header not in starts:
        starts.append(q_header)
    end = lines[-1][-40:] if lines else ""
    return starts, end


def _check_editor_text_js(start_markers: list[str], end_marker: str) -> str:
    starts_js = "[" + ",".join(_js_string(m) for m in start_markers) + "]"
    return (
        "(()=>{"
        "let el=document.activeElement;"
        "if(!el||(!el.isContentEditable&&el.tagName!=='TEXTAREA')){"
        f"el=document.querySelector({json.dumps(_EDITOR_READY_SELECTOR)})||"
        "document.querySelector('[contenteditable=\"true\"],textarea');"
        "}"
        "if(!el)return {started:false,ended:false};"
        "const txt=String(el.value ?? el.innerText ?? '').replace(/\\s+/g,' ');"
        f"const ss={starts_js},e={_js_string(end_marker)};"
        "return {started:ss.some(s=>s&&txt.includes(s)),ended:!!e&&txt.includes(e)};})()"
    )


def _check_prompt_landed(br: Browser, text: str, qid: str) -> tuple[bool, bool]:
    start_markers, end_marker = _prompt_markers(text, qid)
    res = br.eval(_check_editor_text_js(start_markers, end_marker))
    if isinstance(res, dict):
        return bool(res.get("started")), bool(res.get("ended"))
    return False, False


def _insert_prompt(br: Browser, project: Path, qid: str, question: str, window: int) -> None:
    """Insert the prompt into Gemini's editor without premature Enter or double insertion."""
    mp = model_project_path(project).rstrip("/")
    mp_arg = mp or "/"
    q_path = f"{mp}/{STATE_FOLDER}/questions/{qid}.md"

    text = prompt_text(project, qid, question, window)
    paste_js = _paste_js(text)
    spilled = False
    if len(paste_js.encode("utf-8")) > _MAX_PASTE_JS_BYTES:
        write_in(project, f"{STATE_FOLDER}/questions/{qid}.md", question + "\n")
        spilled = True
        short_q = (
            f"The full question is saved at {q_path} "
            f"(too long to paste directly). Read it completely with read_file before answering."
        )
        text = prompt_text(project, qid, short_q, window)
        paste_js = _paste_js(text)

    # Gemini's newer contenteditable editor treats raw newlines in `keyboard inserttext` as Enter,
    # submitting the prompt cut off at the first line. Dispatch a plain-text paste event instead.
    pasted = br.eval(paste_js) is True
    if pasted:
        time.sleep(0.05)
        started, ended = _check_prompt_landed(br, text, qid)
        if not started and not ended:
            time.sleep(0.25)
            started, ended = _check_prompt_landed(br, text, qid)
        if started and ended:
            return
        if started or ended:
            raise RuntimeError("Prompt paste appeared truncated in the Gemini editor; aborting send to avoid a partial or duplicate prompt.")

    # Nothing landed from paste; try one newline-preserving execCommand('insertText') fallback.
    exec_js = _exec_insert_js(text)
    if len(exec_js.encode("utf-8")) <= _MAX_PASTE_JS_BYTES:
        inserted = br.eval(exec_js) is True
        if inserted:
            time.sleep(0.05)
        started, ended = _check_prompt_landed(br, text, qid)
        if inserted and not started and not ended:
            time.sleep(0.25)
            started, ended = _check_prompt_landed(br, text, qid)
        if started and ended:
            return
        if started or ended:
            raise RuntimeError("Prompt insertion appeared truncated in the Gemini editor; aborting send to avoid a partial or duplicate prompt.")

    # Last resort: spill the full question to disk and insert a short single-line pointer once.
    if not spilled:
        write_in(project, f"{STATE_FOLDER}/questions/{qid}.md", question + "\n")
    single_line = (
        f" Read {q_path} completely with read_file to see Question {qid} about {mp_arg}, "
        f"use {CONNECTOR}'s tools to investigate, and hand in your complete Markdown answer with "
        f"`agy-at-home-inbox answer {mp_arg} {qid}`."
    )
    if window <= 0:
        single_line += f" After handing in, reply with one short line and stop; leave {STATE_FOLDER} alone."
    else:
        single_line += f" Keep waiting with `agy-at-home-inbox wait {mp_arg}` for about {window} minutes until SESSION_OVER; leave {STATE_FOLDER} alone."
    single_line = " " + " ".join(single_line.split())
    br.run("keyboard", "inserttext", single_line)
    br.run("wait", "300")


def _find_connector_item(br: Browser, connector: str, tries: int = 6, delay: float = 0.5) -> tuple[str | None, list[str]]:
    pat = re.compile(rf'(?:menuitem|option) "{re.escape(connector)}"[^\n]*?\bref=(e\d+)', re.I)   # Gemini may change the case
    items: list[str] = []
    prev_items: list[str] | None = None
    for i in range(tries):
        snap = br.run("snapshot", "-i")
        m = pat.search(snap)
        if m:
            return "@" + m.group(1), items
        items = list(dict.fromkeys(re.findall(r'(?:menuitem|option) "([^"]+)"', snap)))
        if items and items == prev_items:
            break
        prev_items = items
        if i + 1 < tries:
            time.sleep(delay)
    return None, items


def _open_connector_menu(
    br: Browser,
    box: str,
    connector: str,
    *,
    required: bool = True,
    tries: int = 6,
    delay: float = 0.25,
    clear_first: bool = True,
) -> tuple[str | None, list[str], str]:
    """Type @<connector> into the prompt box and poll the mention menu, retrying once if empty."""
    connector_typed = "@" + (connector.split()[0] if connector.split() else connector)
    br.run("click", box)
    if clear_first:
        br.run("press", "Control+a")
        br.run("press", "Backspace")
    br.run("type", box, connector_typed)
    time.sleep(0.25)
    conn_ref, seen_items = _find_connector_item(br, connector, tries=tries, delay=delay)
    if not conn_ref and not seen_items:
        # On a fresh tab, the first @ typing can happen before the mention menu finishes initializing; retry once.
        if required:
            box = br.ref(_PROMPT_BOX_PATTERN)
        else:
            box = br.try_ref(_PROMPT_BOX_PATTERN, tries=3, delay=0.5) or box
        br.run("click", box)
        br.run("press", "Control+a")
        br.run("press", "Backspace")
        br.run("type", box, connector_typed)
        br.run("wait", "2000")
        conn_ref, seen_items = _find_connector_item(br, connector, tries=6, delay=0.5)
    return conn_ref, seen_items, box


def _env_seconds(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, "")))
    except ValueError:
        return default


# The prompt box shows up before the rest of the page: on a slow connection the Chat/Task switch
# and the mode picker can take many seconds more, so wait for the whole page before looking.
PAGE_LOAD_WAIT = _env_seconds("AGY_AT_HOME_PAGE_WAIT", 60)
TASK_TOGGLE_WAIT = _env_seconds("AGY_AT_HOME_TASK_WAIT", 30)
TASK_TOGGLE_KNOWN_ABSENT_WAIT = 3     # accounts we've already seen without Task mode
ACCOUNT_CACHE = CACHE_DIR / "accounts.json"    # what we've learned about each Google account
FREE_PLAN_RECHECK = 6 * 3600          # how long "no paid plan" is trusted before Neon is tried again


def wait_page_loaded(br: Browser, timeout_s: int | None = None) -> bool:
    """Wait for the Gemini page to finish loading (document.readyState "complete"). Never raises:
    a page that is still loading after the timeout is logged and we carry on."""
    timeout_s = timeout_s or PAGE_LOAD_WAIT
    try:
        br.wait_fn('document.readyState === "complete"', timeout_s * 1000)
        return True
    except (RuntimeError, subprocess.TimeoutExpired):
        log(f"the Gemini page is still loading after {timeout_s}s; carrying on")
        return False


def _account_cache() -> dict:
    try:
        data = json.loads(ACCOUNT_CACHE.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _account_info(account: str) -> dict:
    info = _account_cache().get((account or "default").lower())
    return info if isinstance(info, dict) else {}


def _update_account_info(account: str, **values) -> None:
    """Best effort: the cache only saves time, so a failed write is ignored."""
    try:
        data = _account_cache()
        key = (account or "default").lower()
        entry = data.get(key) if isinstance(data.get(key), dict) else {}
        entry.update(values)
        data[key] = entry
        ACCOUNT_CACHE.parent.mkdir(parents=True, exist_ok=True)
        tmp = ACCOUNT_CACHE.with_name(f"{ACCOUNT_CACHE.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=1))
        tmp.replace(ACCOUNT_CACHE)
    except OSError:
        pass


def _task_mode_known(account: str) -> bool | None:
    value = _account_info(account).get("task_mode")
    return value if isinstance(value, bool) else None


def _remember_task_mode(account: str, has_task: bool) -> None:
    _update_account_info(account, task_mode=has_task)


def remember_plan(account: str, paid: bool) -> None:
    """Record whether `account` has a paid Gemini plan (setup calls this after its probe)."""
    _update_account_info(account, plan="paid" if paid else "free", plan_checked=int(time.time()))


def known_plan(account: str) -> str | None:
    """"paid", "free", or None if we haven't seen this account or the "free" answer is old."""
    info = _account_info(account)
    plan = info.get("plan")
    if plan == "free" and time.time() - float(info.get("plan_checked") or 0) > FREE_PLAN_RECHECK:
        return None
    return plan if plan in ("paid", "free") else None


def find_task_toggle(br: Browser, account: str = "", wait_s: int | None = None,
                     initial_snap: str | None = None) -> str | None:
    """The ref of the Chat/Task switch's "Task" button, or None if it never shows up.
    Looks for up to `wait_s` seconds (default: AGY_AT_HOME_TASK_WAIT, or a few seconds for an
    account already seen without Task mode) and remembers the answer per account."""
    known = _task_mode_known(account)
    if initial_snap:
        ref = _find_in_snap(initial_snap, r'(?:button|tab) "Task"')
        if ref:
            if known is not True:
                _remember_task_mode(account, True)
            return ref
    if wait_s is None:
        wait_s = TASK_TOGGLE_KNOWN_ABSENT_WAIT if known is False else TASK_TOGGLE_WAIT
    tries = max(1, int(wait_s))
    delay = 0.35 if known is False else 0.5
    ref = br.try_ref(r'(?:button|tab) "Task"', tries=tries, delay=delay)
    if ref:
        if known is not True:
            _remember_task_mode(account, True)
        return ref
    if known is not True:               # one slow load shouldn't erase a Task mode we've seen before
        _remember_task_mode(account, False)
    return None


def select_best_mode(br: Browser, account: str) -> str:
    """Model "best": Neon (Deeper analysis) on a paid plan, Auto otherwise. Tested at the start of each
    chat against the account that's signed in now, so a switch to another account (or a plan that
    ran out) is handled without changing any setting. Returns the picker's label."""
    who = account or "this account"
    plan = known_plan(account)
    if plan != "free":
        ok, current, asked_upgrade = _select_mode(br, MODELS["deep"], alias=_CANONICAL_ALIASES.get("deep"))
        if ok:
            if plan != "paid":
                remember_plan(account, True)
            log(f"model: {current}")
            return current
        # A paid account whose picker just didn't switch keeps its record; an upgrade prompt is proof.
        if asked_upgrade or plan is None:
            remember_plan(account, False)
        why = "Gemini asks to upgrade" if asked_upgrade else f'the mode stayed on "{current or "unknown"}"'
        log(f"{who} can't use Neon ({why}); using Auto")
    ok, current, _ = _select_mode(br, MODELS["auto"])
    if not ok:
        raise PlanError(f'Couldn\'t switch Gemini to Auto (the mode is "{current or "unknown"}").')
    log(f"model: {current}" + (f" ({who} has no paid plan)" if plan == "free" else ""))
    return current


@contextmanager
def _front_tab(br: Browser):
    """Ardia only delivers clicks and typing to the tab it's showing, and one window shows one tab, so
    chats take turns while they set up and send. Reading the page works in the background."""
    if not getattr(br, "ardia", False):
        yield
        return
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    with open(CACHE_DIR / "ardia-front-tab.lock", "a") as f:
        start = time.time()
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.time() - start > 600:
                    raise RuntimeError("another chat has held Ardia's front tab for 10 minutes")
                time.sleep(0.5)
        if time.time() - start > 1:
            log(f"waited {time.time() - start:.0f}s for another chat to finish setting up in Ardia")
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _takes_front_tab(fn):
    def wrapper(br: Browser, *args, **kwargs):
        with _front_tab(br):
            return fn(br, *args, **kwargs)
    wrapper.__name__, wrapper.__doc__ = fn.__name__, fn.__doc__
    return wrapper


@_takes_front_tab
def start_chat(br: Browser, project: Path, qid: str, question: str, window: int, model: str | None,
               task: bool = False, account: str = ACCOUNT, connector: str | None = None,
               thinking: str | None = None) -> str:
    connector = connector or CONNECTOR
    if model in _NEON_EFFORTS:
        thinking = thinking or _NEON_EFFORTS[model]
        model = "deep"
    ensure_browser()
    br.close_tabs()                                # the previous session's tab, if any
    br.open_tab(chat_url(account))
    br.wait_fn(_EDITOR_READY_JS, 30000)
    wait_page_loaded(br)
    shown_email = check_account(br, account)
    if account:
        log(f"account: {account}")
    global _PICKED_LABEL
    if model == "best":
        _PICKED_LABEL = select_best_mode(br, shown_email or account)
    elif model:
        resolved = _MODEL_ALIASES.get(model, model)
        want = MODELS[resolved]
        alias = model if model in _MODEL_ALIASES else _CANONICAL_ALIASES.get(resolved)
        ok, current, asked_upgrade = _select_mode(br, want, alias=alias)
        if asked_upgrade:
            raise PlanError(
                f'This Google account can\'t use "{want}": Gemini asks to upgrade. '
                'Use -m best (Neon when the account has a paid plan, Auto otherwise) or -m auto, or sign in with another account.'
            )
        if not ok:
            raise PlanError(
                f'This Google account can\'t use "{want}": mode stayed on "{current or "unknown"}". '
                'Use -m best (Neon when the account has a paid plan, Auto otherwise) or -m auto, or sign in with another account.'
            )
        log(f"model: {current}")
        _PICKED_LABEL = current
    last_snap = getattr(br, "_last_snap", None)
    in_task_mode = False
    if task:   # Task mode (the Chat/Task switch under the prompt box)
        task_btn = find_task_toggle(br, shown_email or account, initial_snap=last_snap)
        if task_btn:
            br.run("click", task_btn)
            last_snap = None   # Task mode updates the prompt box ref/label
            # The editor cycles the placeholder ("Describe task" / "Try @ for more"), so prefer the toggle state
            br.wait_fn(
                '[...document.querySelectorAll("button[aria-pressed=true],[role=tab][aria-selected=true]")].some(b => b.innerText.trim() === "Task") || '
                '/describe (a )?task/i.test(document.querySelector(".ql-editor")?.dataset.placeholder || "") || '
                '[...document.querySelectorAll("[role=\\"textbox\\"]")].some(el => /describe (a )?task/i.test(el.getAttribute("aria-label") || ""))',
                15000,
            )
            in_task_mode = True
            log("mode: Task")
        elif _task_mode_known(shown_email or account):
            log(f"the Task switch didn't load within {TASK_TOGGLE_WAIT}s (slow connection?); using Chat for this chat")
        else:
            log("this account has no Task mode; using Chat")
    if thinking:
        if in_task_mode:
            log(f"thinking: skipped ({thinking}) — Gemini Task mode always uses standard thinking")
        else:
            updated_label = _select_thinking_level(br, thinking)
            last_snap = None   # Thinking level submenu interaction invalidates prior refs
            if updated_label:
                _PICKED_LABEL = updated_label
    dlg = _visible_dialog(br)
    if dlg:
        heading = dlg.get("heading") or ""
        body = " ".join((dlg.get("text") or "").split())[:300]
        detail = f"{heading}: {body}" if heading and not body.startswith(heading) else (body or heading or "unknown dialog")
        raise RuntimeError(f"A dialog is covering the Gemini page: {detail}")
    box = (_find_in_snap(last_snap, _PROMPT_BOX_PATTERN) if last_snap else None) or br.ref(_PROMPT_BOX_PATTERN)
    conn_ref, seen_items, box = _open_connector_menu(br, box, connector, required=True, clear_first=False)
    if not conn_ref:
        msg = (
            f'No connector named "{connector}" in this account\'s Gemini. '
            'Add it with "agy-at-home setup", or set AGY_AT_HOME_CONNECTOR to the name you gave it.'
        )
        if seen_items:
            msg += " Available menu items: " + ", ".join(seen_items)
        else:
            msg += " No menu items appeared."
        raise ConnectorError(msg)
    br.run("click", conn_ref)
    _insert_prompt(br, project, qid, question, window)
    send_btn = br.try_ref(_SEND_BUTTON_PATTERN, tries=2, delay=0.3)
    if send_btn:
        try:
            br.run("click", send_btn)
        except RuntimeError:
            br.run("press", "Enter")
    else:
        br.run("press", "Enter")
    # Sent once the model starts generating; the chat's own URL can take a while to appear.
    br.wait_fn('!!document.querySelector("button[aria-label*=\\"Stop\\"]") || '
               '/\\/app\\/[0-9a-f]+/.test(location.pathname)', 60000)
    return br.run("get", "url")


def probe_account(account: str | None = None, connector: str | None = None) -> dict:
    """Open Gemini for `account` in a new tab, inspect it, close the tab. Never sends a message.
    Pass `account=""` to inspect the profile's default account; `None` uses the configured ACCOUNT.
    Returns {"account": <email shown>, "modes": {"auto": True, "fast": bool, "deep": bool, "code": bool},
             "task_mode": bool, "connector": bool, "url_prefix": "https://gemini.google.com/u/<n>"}"""
    account = ACCOUNT if account is None else account
    connector = connector or CONNECTOR
    ensure_browser()
    br = Browser(session="agyh-probe")
    with _front_tab(br):
        br.open_tab(chat_url(account))
        try:
            br.wait_fn(_EDITOR_READY_JS, 30000)
            wait_page_loaded(br)
            shown_account = check_account(br, account)
            url = br.run("get", "url", check=False)
            m_prefix = re.match(r"(https://[^/]+/u/\d+)", url) or re.match(r"(https://[^/]+)", url)
            url_prefix = m_prefix.group(1) if m_prefix else "https://gemini.google.com"

            modes: dict[str, bool] = {"auto": True, "fast": False, "deep": False, "code": False}
            if br.try_ref(r'button "(?:Open mode picker|Selected model:)', tries=10, delay=1.0):
                initial = _read_picker_mode(br.run("snapshot", "-i"))
                labels: dict[str, str] = {}
                for key in ("fast", "deep", "code"):
                    ok, label, _ = _select_mode(br, MODELS[key])
                    modes[key] = ok
                    if ok:
                        labels[key] = label
                # Leave the picker as the user had it
                back = next((k for k, lbl in labels.items() if lbl.lower() == initial.lower()), None)
                back = back or next((k for k in MODELS if MODELS[k].lower() == initial.lower()), "auto")
                _select_mode(br, MODELS[back])

            # Setup reports this once, so give the switch the full wait even if we've seen no Task mode before
            task_mode = bool(find_task_toggle(br, shown_account or account, wait_s=TASK_TOGGLE_WAIT))

            has_connector = False
            box = br.try_ref(_PROMPT_BOX_PATTERN, tries=3, delay=0.5)
            if box:
                conn_ref, _, box = _open_connector_menu(br, box, connector, required=False, tries=3, delay=0.5)
                has_connector = bool(conn_ref)
                br.run("press", "Escape", check=False)
                br.run("click", box, check=False)
                br.run("press", "Control+a", check=False)
                br.run("press", "Backspace", check=False)

            return {
                "account": shown_account,
                "modes": modes,
                "task_mode": task_mode,
                "connector": has_connector,
                "url_prefix": url_prefix,
            }
        finally:
            br.close_tabs()


# ---------------------------------------------------------------- main


def _main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("question", nargs="*")
    ap.add_argument("-C", "--project", default=".", help="project folder (default: current directory)")
    ap.add_argument("--model", choices=["best", *MODELS, *_NEON_EFFORTS, *_MODEL_ALIASES],
                    metavar="best|deep|fast|code|auto",
                    help="model for a new chat: best (Deeper analysis on a paid plan, Auto otherwise), deep, fast, code, "
                         "or auto (default: whatever the UI has selected)")
    ap.add_argument("--thinking", choices=list(THINKING_LEVELS), default=None,
                    help="thinking level in Chat mode for models that support it: low, medium, or high (ignored in Task mode)")
    ap.add_argument("--new", action="store_true", help="always start a new chat")
    ap.add_argument("--inbox-only", action="store_true",
                    help="never touch the browser: queue for the open session, fail (exit 4) if there is none")
    ap.add_argument("--task", action="store_true", help="start new chats in Task mode instead of Chat")
    ap.add_argument("--window", type=int, default=10, help="minutes a new session keeps taking questions (default 10)")
    ap.add_argument("--timeout", type=int, default=900, help="seconds to wait for the answer (default 900)")
    ap.add_argument("--account", default=ACCOUNT,
                    help="Google account to run as (default: $AGY_AT_HOME_ACCOUNT, else the browser's default account)")
    ap.add_argument("--print-prompt", action="store_true",
                    help="don't touch the browser: print the prompt to paste into the chat yourself, then exit")
    ap.add_argument("--probe", action="store_true",
                    help="inspect the Gemini account (modes, Task toggle, connector) and print JSON, then exit")
    a = ap.parse_args(argv)

    if a.probe:
        print(json.dumps(probe_account(account=a.account, connector=CONNECTOR)))
        return 0

    question = " ".join(a.question).strip() or sys.stdin.read().strip()
    if not question:
        ap.error("no question given")
    project = Path(a.project).resolve()
    if not project.is_dir():
        ap.error(f"{project} is not a folder")
    if not a.inbox_only and not a.print_prompt:
        check_mcp_server()
        model_project_path(project)   # fail early if a sandboxed server can't show this folder
    d = project / STATE_FOLDER
    for sub in ("questions", "answers"):
        os.close(_dir(project, STATE_FOLDER, sub, create=True))
    try:
        if f"/{STATE_FOLDER}/questions/" not in (read_in(project, ".git/info/exclude") or ""):
            dfd = _dir(project, ".git", "info")
            try:
                fd = os.open("exclude", os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
                             0o644, dir_fd=dfd)
            finally:
                os.close(dfd)
            with open(fd, "a") as f:
                f.write(f"\n# agy-at-home bridge\n/{STATE_FOLDER}/questions/\n/{STATE_FOLDER}/answers/\n"
                        f"/{STATE_FOLDER}/bridge.json*\n/{STATE_FOLDER}/.bridge.lock\n")
    except (OSError, RuntimeError):
        pass  # no plain .git/info folder (not a repo, or a worktree where .git is a file)

    br = Browser(project)
    t0 = time.time()

    effective_thinking = None if a.task else (a.thinking or _NEON_EFFORTS.get(a.model or ""))

    def new_session(st: dict, qid: str) -> None:
        st["session"] = {"id": secrets.token_hex(4), "started": time.time(),
                         "deadline": time.time() + a.window * 60, "heartbeat": 0,
                         "thinking": effective_thinking}
        st.setdefault("delivered", []).append(qid)

    with locked(project):
        st = load(project)
        nums = [int(m.group(1)) for n in list_in(project, f"{STATE_FOLDER}/questions") if (m := re.fullmatch(r"q(\d+)\.md", n))]
        qid = f"q{max(nums + [st.get('next', 1) - 1]) + 1}"
        st["next"] = int(qid[1:]) + 1
        write_in(project, f"{STATE_FOLDER}/questions/{qid}.md", question + "\n")
        thinking_changed = bool(
            effective_thinking
            and not a.inbox_only
            and (st.get("session") or {}).get("thinking") != effective_thinking
        )
        fresh = a.new or thinking_changed or not alive(st.get("session"), time.time())
        if fresh and a.inbox_only:
            unlink_in(project, f"{STATE_FOLDER}/questions/{qid}.md")
            st["next"] = int(qid[1:])
            save(project, st)
            log("no open session for this project (--inbox-only)")
            return 4
        if fresh:
            new_session(st, qid)
        save(project, st)

    if a.print_prompt:
        print(prompt_text(project, qid, question, a.window))
        log(f"{qid}: paste the prompt into a Gemini chat with {CONNECTOR} enabled. The answer will appear at "
            f"{d / 'answers' / (qid + '.md')}")
        return 0
    if fresh:
        log(f"{qid}: opening a new chat for {project}")
        url = start_chat(br, project, qid, question, a.window, a.model, a.task, a.account,
                         thinking=effective_thinking)
        with locked(project):
            st = load(project)
            st["session"]["chat"] = url
            save(project, st)
        log(f"chat: {url}")
    else:
        log(f"{qid}: queued for the open session ({st['session'].get('chat', '')})")

    answer = d / "answers" / f"{qid}.md"   # for messages; read and written via answer_rel
    answer_rel = f"{STATE_FOLDER}/answers/{qid}.md"
    last_check, restarted, idle_checks = 0.0, False, 0
    while time.time() - t0 < a.timeout:
        text = read_in(project, answer_rel)
        if text is not None:
            if text:
                log(f"{qid}: answered after {time.time() - t0:.0f}s")
                if not a.inbox_only and a.model:
                    _warn_if_mode_switched(br, a.model)
                print(text)
                return 0
        elif a.inbox_only and time.time() - last_check > 15:
            last_check = time.time()
            with locked(project):
                st = load(project)
            s = st.get("session") or {}
            if qid not in st.get("delivered", []) and not alive(s, time.time()):
                log(f"{qid}: the session stopped waiting before picking this up (--inbox-only)")
                return 4
        elif not a.inbox_only and time.time() - last_check > 15:
            last_check = time.time()
            with locked(project):
                st = load(project)
                s = st.get("session") or {}
                delivered = qid in st.get("delivered", [])
            url = br.run("get", "url", check=False)
            if re.search(r"/app/[0-9a-f]+", url) and s.get("chat") != url and s.get("chat", "").rstrip("/").endswith("/app"):
                with locked(project):          # the chat got its permanent URL after we started
                    st = load(project)
                    st["session"]["chat"] = s["chat"] = url
                    save(project, st)
                log(f"chat: {url}")
            on_chat = bool(s.get("chat")) and url == s["chat"]
            if on_chat:
                if br.allow_prompts():
                    log(f"{qid}: allowed a tool permission prompt once")
                    idle_checks = 0
                    continue
                idle_checks = 0 if br.generating() else idle_checks + 1
                ended = idle_checks >= 2 and time.time() - s.get("started", 0) > 60
            else:   # can't see the chat tab; judge by the session heartbeat instead
                ended = not delivered and not alive(s, time.time())
            if ended and read_in(project, answer_rel) is None:
                # The turn has ended without writing the answer file.
                reply = br.last_reply().strip()
                banners = br.page_banners()
                limit_msg = extract_limit_message(*banners, reply=reply)
                if limit_msg:
                    raise UsageLimitError(f'Gemini usage limit reached: "{limit_msg}"')
                no_tools = bool(NO_TOOLS.search(reply[:600]))
                if no_tools:
                    log(f"{qid}: model says it has no tools in that chat: {reply[:160]!r}")
                if delivered and reply and not no_tools and "Let Gemini use" not in reply:
                    log(f"{qid}: turn ended without writing the file; using its chat reply")
                    write_in(project, answer_rel, reply + "\n")
                    continue
                if restarted and no_tools:
                    log(f"{qid}: Gemini reports it has no tools in this chat even after a retry "
                        "(likely causes: connector turned off for this chat, tool-call limit, or the server just restarted).")
                    return 3
                if not restarted:
                    restarted = True
                    with locked(project):
                        st = load(project)
                        if qid in st.get("delivered", []):
                            st["delivered"].remove(qid)
                        new_session(st, qid)
                        save(project, st)
                    log(f"{qid}: the session has ended; opening a new chat")
                    url = start_chat(br, project, qid, question, a.window, a.model, a.task, a.account,
                                     thinking=effective_thinking)
                    with locked(project):
                        st = load(project)
                        st["session"]["chat"] = url
                        save(project, st)
                    log(f"chat: {url}")
        time.sleep(0.25)
    log(f"{qid}: no answer within {a.timeout}s; it may still arrive at {answer}")
    return 1


def main(argv: list[str] | None = None) -> int:
    try:
        return _main(argv)
    except BridgeError as e:
        log(f"error: {e}")
        return e.exit_code
    except RuntimeError as e:
        log(f"error: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
