#!/usr/bin/env bash
# AGY at Home server control. Usage: ./run.sh status|start|restart|stop|logs|passphrase [new]
# Config (access mode, folder, network) lives in ~/.config/agy-at-home/server.env
cd "$(dirname "$0")"
ENVF="${XDG_CONFIG_HOME:-$HOME/.config}/agy-at-home/server.env"
conf() { grep -m1 "^$1=" "$ENVF" 2>/dev/null | cut -d= -f2-; }
STATE_DIR="$(conf STATE_DIR)"
STATE_DIR="${STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/agy-at-home}"
STATE_DIR="${STATE_DIR/#\~/$HOME}"
UNITS=(agy-at-home-server.service)
systemctl --user cat agy-at-home-tunnel.service >/dev/null 2>&1 && UNITS+=(agy-at-home-tunnel.service)
case "${1:-status}" in
  start) systemctl --user enable --now "${UNITS[@]}" ;;
  restart) systemctl --user daemon-reload; systemctl --user restart "${UNITS[@]}" ;;
  stop) systemctl --user disable --now "${UNITS[@]}" ;;
  logs) journalctl --user $(printf -- '-u %s ' "${UNITS[@]}") -n 60 --no-pager; exit ;;
  passphrase)
    if [ -n "${2:-}" ]; then
      mkdir -p "$STATE_DIR" && chmod 700 "$STATE_DIR"
      tmp="$STATE_DIR/.passphrase.new.$$"
      ( umask 077; printf '%s' "$2" > "$tmp" )
      chmod 600 "$tmp"
      mv -f "$tmp" "$STATE_DIR/passphrase"
      systemctl --user restart agy-at-home-server.service
    else
      cat "$STATE_DIR/passphrase"; echo; exit
    fi ;;
esac
sleep 2
for u in "${UNITS[@]}"; do echo "$u: $(systemctl --user is-active "$u")"; done
echo "MCP URL: $(conf PUBLIC_URL)/mcp"
PORT_VAL="$(conf PORT)"
curl -s --noproxy '*' --max-time 3 "http://127.0.0.1:${PORT_VAL:-8791}/health"; echo
