#!/bin/sh
# Install neon-acp and check the rest of the setup.
#
#   ./install.sh                     installs ~/.local/bin/neon-acp
#   PREFIX=/usr/local/bin ./install.sh
#
# It also creates ~/.config/neon-acp/config from config.example (if you don't have one yet),
# then runs `neon-acp doctor`, which tells you what else is missing and how to fix it.
set -e
cd "$(dirname "$0")"
PREFIX="${PREFIX:-$HOME/.local/bin}"
CONF_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/neon-acp"

PY=/usr/bin/python3
if ! "$PY" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
  echo "neon-acp needs /usr/bin/python3 version 3.10 or newer (found: $("$PY" --version 2>&1 || echo none))."
  echo "Install a newer python3, or edit the first line of neon_acp.py to point at one."
  exit 1
fi

mkdir -p "$PREFIX"
install -m 755 neon_acp.py "$PREFIX/neon-acp"
echo "installed $PREFIX/neon-acp"
case ":$PATH:" in *":$PREFIX:"*) ;; *) echo "note: $PREFIX isn't on your PATH; use the full path, or add it." ;; esac

if [ ! -e "$CONF_DIR/config" ]; then
  mkdir -p "$CONF_DIR"
  cp config.example "$CONF_DIR/config"
  echo "created $CONF_DIR/config (every line is optional; edit it if doctor says so)"
fi

echo
"$PREFIX/neon-acp" doctor || true
echo
echo "Register it with your ACP client:  $PREFIX/neon-acp config"
