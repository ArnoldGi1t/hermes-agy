#!/usr/bin/env bash
# Set up the AGY at Home MCP server as systemd user services.
#
#   ./install.sh <public-url> [full|<folder>] [--tunnel <cloudflared-config.yml>]
#
#   <public-url>  the https URL your tunnel serves, e.g. https://mcp.example.com (no trailing path)
#   full          whole-machine access (default). A folder path gives sandboxed access to that folder.
#   --tunnel      also run `cloudflared tunnel --config <file> run` as a service
#
# Re-running it updates the config and restarts the service.
set -euo pipefail
cd "$(dirname "$0")"
DIR="$PWD"

URL="${1:-}"; MODE="${2:-full}"; TUNNEL=""
[ -n "$URL" ] && [[ "$URL" == https://* ]] || { sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 1; }
URL="${URL%/}"; URL="${URL%/mcp}"
if [ "${3:-}" = "--tunnel" ]; then TUNNEL="${4:?--tunnel needs a cloudflared config file}"; fi

command -v uv >/dev/null || { echo "uv is required: https://docs.astral.sh/uv/getting-started/installation/"; exit 1; }
command -v bwrap >/dev/null || { echo "bubblewrap is required: sudo apt install bubblewrap (or your distro's package)"; exit 1; }
command -v systemctl >/dev/null || { echo "systemd is required for this installer; see docs/server.md for running server.py by hand"; exit 1; }

uv sync

CONF="${XDG_CONFIG_HOME:-$HOME/.config}/agy-at-home"
UNITS="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
STATE_DIR="${STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/agy-at-home}"
OLD_ENV="${XDG_CONFIG_HOME:-$HOME/.config}/fatypc/env"
if [ ! -f "$CONF/server.env" ] && [ -f "$OLD_ENV" ]; then
  echo "Note: old settings found at $OLD_ENV; move any custom values into $CONF/server.env and remove the old folder when ready."
fi

mkdir -p "$CONF" "$UNITS" "$STATE_DIR"
chmod 700 "$CONF" "$STATE_DIR"

SERVER_PATH="$PATH"
case ":$SERVER_PATH:" in
  *:/usr/local/bin:*) ;;
  *) SERVER_PATH="/usr/local/bin:$SERVER_PATH" ;;
esac

{
  echo "PUBLIC_URL=$URL"
  echo "PORT=${PORT:-8791}"
  echo "STATE_DIR=$STATE_DIR"
  if [ "$MODE" = full ]; then echo "ACCESS=full"; else echo "WORKSPACE=$(realpath "$MODE")"; echo "#ALLOW_NETWORK=1"; fi
  echo "#AGY_AT_HOME_HIDDEN=~/.config/some-secret:~/.password-store"
  echo "#AGY_AT_HOME_READONLY=~/.npmrc"
  echo "#AGY_AT_HOME_WRITABLE=~/.cargo/bin"
  # Commands run by the model use this PATH (systemd's default one is minimal).
  echo "PATH=$SERVER_PATH"
} > "$CONF/server.env"
chmod 600 "$CONF/server.env"

cat > "$UNITS/agy-at-home-server.service" <<UNIT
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

ENABLE=(agy-at-home-server.service)
if [ -n "$TUNNEL" ]; then
  cat > "$UNITS/agy-at-home-tunnel.service" <<UNIT
[Unit]
Description=cloudflared tunnel for AGY at Home

[Service]
WorkingDirectory=$DIR
ExecStart=$(command -v cloudflared) --no-autoupdate tunnel --config $(realpath "$TUNNEL") run
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
UNIT
  ENABLE+=(agy-at-home-tunnel.service)
fi

systemctl --user daemon-reload
systemctl --user enable --now "${ENABLE[@]}"
systemctl --user restart agy-at-home-server.service
sleep 2
echo
echo "service: $(systemctl --user is-active agy-at-home-server.service)"
echo "MCP URL: $URL/mcp"
echo "Passphrase (asked once when you connect the app): $(cat "$STATE_DIR/passphrase")"
echo "Config:  $CONF/server.env   (edit, then ./run.sh restart)"
loginctl show-user "$USER" -p Linger 2>/dev/null | grep -q yes || \
  echo "Tip: run 'sudo loginctl enable-linger $USER' so the services start at boot without a login."
