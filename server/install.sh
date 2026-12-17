#!/usr/bin/env bash
# Set up the AGY at Home MCP server as systemd user services.
#
#   ./install.sh <public-url> [full|<folder>] [--tunnel <cloudflared-config.yml> | --ngrok <domain> | --no-tunnel]
#
#   <public-url>  the https URL your tunnel serves, e.g. https://mcp.example.com (no trailing path)
#   full          whole-machine access (default). A folder path gives sandboxed access to that folder.
#   --tunnel      also run `cloudflared tunnel --config <file> run` as a service
#   --ngrok       also run `ngrok http --url=<domain> <port>` as a service
#   --no-tunnel   stop and remove any previously installed agy-at-home-tunnel.service
#
# Re-running it is idempotent: it updates the config (preserving existing PORT) and restarts the service.
set -euo pipefail
cd "$(dirname "$0")"
DIR="$PWD"

usage() {
  sed -n '2,12p' "./$(basename "$0")" | sed 's/^# \{0,1\}//'
}

ORIG_ARGS=("$@")
if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
  usage
  exit 0
fi

URL="${1:-}"
[ -n "$URL" ] && [[ "$URL" == https://* ]] || { usage; exit 1; }
URL="${URL%/}"; URL="${URL%/mcp}"
shift

MODE="full"
TUNNEL=""
NGROK_DOMAIN=""
NO_TUNNEL=0

if [ "$#" -gt 0 ] && [[ "$1" != --* ]]; then
  MODE="$1"
  shift
fi

while [ "$#" -gt 0 ]; do
  case "$1" in
    --tunnel)
      TUNNEL="${2:?--tunnel needs a cloudflared config file}"
      shift 2
      ;;
    --ngrok)
      NGROK_DOMAIN="${2:?--ngrok needs a static domain}"
      shift 2
      ;;
    --no-tunnel)
      NO_TUNNEL=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "error: unknown argument: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

if [ "$(id -u)" -eq 0 ]; then
  if [ -n "${SUDO_USER:-}" ]; then
    echo "error: don't run server/install.sh with sudo. Run it as $SUDO_USER." >&2
  else
    echo "error: don't run server/install.sh as root. Log in as a normal user and run it." >&2
  fi
  exit 2
fi

if [ "$MODE" != "full" ] && [ ! -d "$MODE" ]; then
  echo "error: sandbox folder does not exist: $MODE" >&2
  exit 1
fi

command -v uv >/dev/null || { echo "uv is required: https://docs.astral.sh/uv/getting-started/installation/"; exit 1; }
command -v bwrap >/dev/null || { echo "bubblewrap is required: sudo apt install bubblewrap (or your distro's package)"; exit 1; }
command -v systemctl >/dev/null || { echo "systemd is required for this installer; see docs/server.md for running server.py by hand"; exit 1; }

if [ -n "$TUNNEL" ]; then
  command -v cloudflared >/dev/null || { echo "cloudflared is required for --tunnel"; exit 1; }
  [ -f "$TUNNEL" ] || { echo "error: tunnel config not found: $TUNNEL" >&2; exit 1; }
fi
if [ -n "$NGROK_DOMAIN" ]; then
  command -v ngrok >/dev/null || { echo "ngrok is required for --ngrok"; exit 1; }
fi

uv sync

CONF="${XDG_CONFIG_HOME:-$HOME/.config}/agy-at-home"
UNITS="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
OLD_ENV="${XDG_CONFIG_HOME:-$HOME/.config}/fatypc/env"
if [ ! -f "$CONF/server.env" ] && [ -f "$OLD_ENV" ]; then
  echo "Note: old settings found at $OLD_ENV; move any custom values into $CONF/server.env and remove the old folder when ready."
fi

# Respect existing PORT and STATE_DIR in server.env when not explicitly overridden in the environment.
existing_conf() {
  [ -f "$CONF/server.env" ] || return 0
  grep -m1 "^$1=" "$CONF/server.env" 2>/dev/null | cut -d= -f2- || true
}
EXISTING_PORT="$(existing_conf PORT)"
EXISTING_PORT="${EXISTING_PORT#\"}"
EXISTING_PORT="${EXISTING_PORT%\"}"
EXISTING_PORT="${EXISTING_PORT#\'}"
EXISTING_PORT="${EXISTING_PORT%\'}"
EXISTING_STATE="$(existing_conf STATE_DIR)"
PORT_VAL="${PORT:-${EXISTING_PORT:-8791}}"
PORT_VAL="${PORT_VAL#\"}"
PORT_VAL="${PORT_VAL%\"}"
PORT_VAL="${PORT_VAL#\'}"
PORT_VAL="${PORT_VAL%\'}"
if ! [[ "$PORT_VAL" =~ ^[0-9]+$ ]] || [ "$PORT_VAL" -lt 1 ] || [ "$PORT_VAL" -gt 65535 ]; then
  echo "error: invalid PORT value: $PORT_VAL (must be an integer between 1 and 65535)" >&2
  exit 1
fi
STATE_DIR="${STATE_DIR:-${EXISTING_STATE:-${XDG_STATE_HOME:-$HOME/.local/state}/agy-at-home}}"
STATE_DIR="${STATE_DIR/#\~/$HOME}"

# Refuse to start into a crash loop if another program already holds PORT_VAL.
if command -v python3 >/dev/null; then
  PORT_CHECK_OUT=""
  if ! PORT_CHECK_OUT="$(python3 - "$PORT_VAL" "${EXISTING_PORT:-}" <<'PYEOF'
import re, socket, subprocess, sys

port = int(sys.argv[1])
existing_port = sys.argv[2]


def bindable(p: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", p))
        return True
    except OSError:
        return False
    finally:
        s.close()


if bindable(port):
    sys.exit(0)

# Port is in use; check if our own unit holds it.
ours = False
try:
    r = subprocess.run(
        ["systemctl", "--user", "show", "agy-at-home-server.service",
         "-p", "ActiveState", "-p", "MainPID", "-p", "ControlGroup"],
        capture_output=True, text=True, timeout=5,
    )
    props = dict(line.split("=", 1) for line in r.stdout.splitlines() if "=" in line)
    if props.get("ActiveState") == "active":
        main_pid = int(props.get("MainPID") or 0)
        cgroup = props.get("ControlGroup", "").strip()
        pid = None
        try:
            ss = subprocess.run(["ss", "-ltnpH", f"sport = :{port}"], capture_output=True, text=True, timeout=5)
            m = re.search(r"pid=(\d+)", ss.stdout)
            if m:
                pid = int(m.group(1))
        except OSError:
            pass
        if pid is not None:
            if main_pid and pid == main_pid:
                ours = True
            elif cgroup:
                try:
                    with open(f"/proc/{pid}/cgroup") as f:
                        proc_cg = f.read()
                    cg_prefix = cgroup.rstrip("/") + "/"
                    for line in proc_cg.splitlines():
                        parts = line.split(":", 2)
                        if len(parts) == 3:
                            cg_path = parts[2].strip()
                            if cg_path == cgroup or cg_path.startswith(cg_prefix):
                                ours = True
                                break
                except OSError:
                    ours = False
        elif existing_port and existing_port == str(port):
            ours = True
except (OSError, subprocess.SubprocessError, ValueError):
    pass

if ours:
    sys.exit(0)

suggested = port + 1
for cand in range(max(port + 1, 8792), 8892):
    if bindable(cand):
        suggested = cand
        break
print(suggested)
sys.exit(1)
PYEOF
  )"; then
    SUGGESTED="${PORT_CHECK_OUT:-$((PORT_VAL + 1))}"
    printf 'error: port %s is used by another program; pick another: PORT=%s ./install.sh' "$PORT_VAL" "$SUGGESTED" >&2
    for arg in "${ORIG_ARGS[@]}"; do
      printf ' %q' "$arg" >&2
    done
    printf '\n' >&2
    exit 1
  fi
fi

mkdir -p "$CONF" "$UNITS" "$STATE_DIR"
chmod 700 "$CONF" "$STATE_DIR"

SERVER_PATH="$PATH"
case ":$SERVER_PATH:" in
  *:/usr/local/bin:*) ;;
  *) SERVER_PATH="/usr/local/bin:$SERVER_PATH" ;;
esac

ENV_TMP="$CONF/.server.env.new.$$"
UNIT_TMP="$UNITS/.agy-at-home-server.service.new.$$"
TUNNEL_TMP="$UNITS/.agy-at-home-tunnel.service.new.$$"
trap 'rm -f "$ENV_TMP" "$UNIT_TMP" "$TUNNEL_TMP"' EXIT

(
  umask 077
  {
    echo "PUBLIC_URL=$URL"
    echo "PORT=$PORT_VAL"
    echo "STATE_DIR=$STATE_DIR"
    if [ "$MODE" = full ]; then
      echo "ACCESS=full"
    else
      echo "WORKSPACE=$(realpath "$MODE")"
      echo "#ALLOW_NETWORK=1"
    fi
    echo "#AGY_AT_HOME_HIDDEN=~/.config/some-secret:~/.password-store"
    echo "#AGY_AT_HOME_READONLY=~/.npmrc"
    echo "#AGY_AT_HOME_WRITABLE=~/.cargo/bin"
    # Commands run by the model use this PATH (systemd's default one is minimal).
    echo "PATH=$SERVER_PATH"
    # Keep settings you added yourself (AGY_AT_HOME_HIDDEN, ALLOW_NETWORK, ...) when re-run.
    if [ -f "$CONF/server.env" ]; then
      grep -Ev '^[[:space:]]*(#|$)|^(PUBLIC_URL|PORT|STATE_DIR|ACCESS|WORKSPACE|PATH)=' "$CONF/server.env" || true
    fi
  } > "$ENV_TMP"
)
chmod 600 "$ENV_TMP"
mv -f "$ENV_TMP" "$CONF/server.env"

cat > "$UNIT_TMP" <<UNIT
[Unit]
Description=AGY at Home MCP server
After=network-online.target

[Service]
WorkingDirectory=$DIR
EnvironmentFile=$CONF/server.env
ExecStart=$DIR/serve.sh
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
UNIT
mv -f "$UNIT_TMP" "$UNITS/agy-at-home-server.service"

ENABLE=(agy-at-home-server.service)
if [ -n "$TUNNEL" ]; then
  cat > "$TUNNEL_TMP" <<UNIT
[Unit]
Description=cloudflared tunnel for AGY at Home
After=network-online.target

[Service]
WorkingDirectory=$DIR
ExecStart=$(command -v cloudflared) --no-autoupdate tunnel --config "$(realpath "$TUNNEL")" run
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
UNIT
  mv -f "$TUNNEL_TMP" "$UNITS/agy-at-home-tunnel.service"
  ENABLE+=(agy-at-home-tunnel.service)
elif [ -n "$NGROK_DOMAIN" ]; then
  cat > "$TUNNEL_TMP" <<UNIT
[Unit]
Description=ngrok tunnel for AGY at Home
After=network-online.target

[Service]
WorkingDirectory=$DIR
ExecStart=$(command -v ngrok) http --url=$NGROK_DOMAIN $PORT_VAL
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
UNIT
  mv -f "$TUNNEL_TMP" "$UNITS/agy-at-home-tunnel.service"
  ENABLE+=(agy-at-home-tunnel.service)
elif [ "$NO_TUNNEL" -eq 1 ] && [ -f "$UNITS/agy-at-home-tunnel.service" ]; then
  systemctl --user disable --now agy-at-home-tunnel.service 2>/dev/null || true
  rm -f "$UNITS/agy-at-home-tunnel.service"
fi

systemctl --user daemon-reload
systemctl --user reset-failed "${ENABLE[@]}" 2>/dev/null || true
systemctl --user enable --now "${ENABLE[@]}"
systemctl --user restart "${ENABLE[@]}"

for _ in 1 2 3 4 5 6 7 8 9 10; do
  [ -s "$STATE_DIR/passphrase" ] && break
  sleep 1
done

echo
echo "service: $(systemctl --user is-active agy-at-home-server.service || true)"
echo "MCP URL: $URL/mcp"
if [ "${AGY_AT_HOME_AGENT:-}" = "1" ]; then
  echo "Passphrase: hidden (run 'agy-at-home server passphrase' in your own terminal to see it)"
elif [ -s "$STATE_DIR/passphrase" ]; then
  echo "Passphrase (asked once when you connect the app): $(cat "$STATE_DIR/passphrase")"
else
  echo "Passphrase: (not generated yet — check 'agy-at-home server logs')"
fi
echo "Config:  $CONF/server.env   (edit, then ./run.sh restart)"
if [ "${AGY_AT_HOME_SETUP:-}" != "1" ]; then
  CUR_USER="${USER:-$(id -un)}"
  loginctl show-user "$CUR_USER" -p Linger 2>/dev/null | grep -q yes || \
    echo "Tip: run 'sudo loginctl enable-linger $CUR_USER' so the services start at boot without a login."
fi
