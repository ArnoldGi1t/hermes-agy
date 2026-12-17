#!/bin/sh
# Install AGY at Home (package, CLI, inbox) and optionally set up the MCP server.
#
#   ./install.sh
#       Installs root-owned into /usr/local/lib/agy-at-home and /usr/local/bin (uses sudo).
#   PREFIX=~/.local ./install.sh
#       Installs into ~/.local/lib/agy-at-home and ~/.local/bin without sudo.
#   ./install.sh --server <public-url> [full|<folder>] [--tunnel <cloudflared.yml>]
#       Also runs server/install.sh with the given arguments.
set -e
cd "$(dirname "$0")"

usage() {
  sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'
}

RUN_SERVER=0
if [ "$#" -gt 0 ]; then
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --server)
      RUN_SERVER=1
      shift
      if [ "$#" -lt 1 ]; then
        echo "error: --server requires <public-url> [full|<folder>] [--tunnel <cloudflared.yml>]" >&2
        usage >&2
        exit 1
      fi
      ;;
    *)
      echo "error: unknown argument: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
fi

PY=/usr/bin/python3
if ! "$PY" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
  echo "AGY at Home needs /usr/bin/python3 version 3.10 or newer (found: $("$PY" --version 2>&1 || echo none))." >&2
  exit 1
fi

if [ -z "${PREFIX:-}" ]; then
  PREFIX="/usr/local"
  USE_SUDO=1
else
  USE_SUDO=0
fi

LIB="$PREFIX/lib/agy-at-home"
BIN="$PREFIX/bin"
CONF_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/agy-at-home"

SUDO=""
OWN=""
if [ "$USE_SUDO" -eq 1 ]; then
  if [ "$(id -u)" -ne 0 ]; then
    SUDO="sudo"
  fi
  OWN="-o root -g root"
else
  echo "note: installing without sudo into $PREFIX."
  echo "      Root-owned install (the default) is safer: in full mode the model has no sudo"
  echo "      and cannot replace files under /usr/local that your editor and shell run."
fi

$SUDO install -d $OWN -m 755 "$LIB/agy_at_home" "$BIN"
$SUDO rm -f "$LIB/agy_at_home"/*.py

for f in agy_at_home/*.py; do
  [ -f "$f" ] || continue
  $SUDO install $OWN -m 644 "$f" "$LIB/agy_at_home/$(basename "$f")"
done

for f in bin/agy-at-home bin/agy-at-home-inbox; do
  if [ -f "$f" ]; then
    $SUDO install $OWN -m 755 "$f" "$BIN/$(basename "$f")"
  fi
done

echo "installed package in $LIB/agy_at_home"
echo "installed commands in $BIN"
case ":$PATH:" in
  *":$BIN:"*) ;;
  *) echo "note: $BIN is not on your PATH; use the full path or add it to PATH." ;;
esac

mkdir -p "$CONF_DIR"
chmod 700 "$CONF_DIR"
if [ ! -e "$CONF_DIR/config" ]; then
  install -m 600 config.example "$CONF_DIR/config"
  echo "created $CONF_DIR/config (every line is optional; edit it if doctor says so)"
fi

if [ "$RUN_SERVER" -eq 1 ]; then
  echo
  ./server/install.sh "$@"
fi

echo
if [ -x "$BIN/agy-at-home" ]; then
  "$BIN/agy-at-home" doctor || true
else
  echo "note: $BIN/agy-at-home was not found; skipping doctor."
fi
echo
echo "Register with an ACP client:  $BIN/agy-at-home config"
