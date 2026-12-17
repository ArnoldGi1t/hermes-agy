# Migrating from neon-acp and fatypc

AGY at Home merges `neon-acp` and `fatypc` into one repository (`Wizhill05/agy-at-home`) and renames all commands, settings, folders and systemd units. There are no automatic fallbacks to old setting names (except hidden `neon`/`hydrogen` model aliases in the bridge for old scripts).

## Name mapping

### Commands, models and identifiers

| Old | New |
|---|---|
| Repos `Wizhill05/neon-acp` and `Wizhill05/fatypc` | `Wizhill05/agy-at-home` |
| `neon-acp` | `agy-at-home` (`agy-at-home acp` for ACP mode) |
| `ask-gemini` | `agy-at-home bridge` (same flags) or `agy-at-home ask` (terminal CLI) |
| `gemini-inbox` | `agy-at-home-inbox` |
| `neon_acp.py` | `agy_at_home/acp.py` (and `cli.py`, `runner.py`, `bridge.py`, etc.) |
| ACP agentInfo `gemini-neon` / "Gemini Neon" | `agy-at-home` / "AGY at Home" |
| Models `neon`, `hydrogen`, `auto` | `deep` ("Deeper analysis"), `fast` ("Everyday help"), `auto` (`neon`/`hydrogen` still accepted as hidden aliases in the bridge) |
| ACP session IDs `neon-<hex>` | `agyh-<hex>` |
| `agent-browser` session `gb-<sha1(path)[:8]>` | `agyh-<sha1(path)[:8]>` |
| Connector name `Fatypc` (typed `@Fatypc`) | `AGY at Home` (typed `@AGY`) |
| MCP server name `fatypc` / "Authorize fatypc" | `agy-at-home` / "Authorize AGY at Home" |
| T3 Code provider instance `gemini-neon` | `agy-at-home` |

### Files, folders and systemd units

| Old | New |
|---|---|
| `<project>/.gemini/` (`questions/`, `answers/`, `bridge.json`, `.bridge.lock`) | `<project>/.agy-at-home/` (same contents) |
| `~/.config/neon-acp/config` | `~/.config/agy-at-home/config` |
| `~/.config/fatypc/env` | `~/.config/agy-at-home/server.env` |
| `~/.config/fatypc/chrome-profile` | `~/.config/agy-at-home/browser-profile` |
| `~/fatypc/state/` (`passphrase`, `oauth.json`, `activity.jsonl`) | `~/.local/state/agy-at-home/` |
| `~/.cache/neon-acp/` (`sessions/`, `active/`, `proxy.log`) | `~/.cache/agy-at-home/` (`sessions/`, `active/`, `cli-last/`, `agent.log`) |
| `/tmp/fatypc-chrome.log` | `~/.cache/agy-at-home/browser.log` |
| `fatypc.service` | `agy-at-home-server.service` |
| `fatypc-tunnel.service` | `agy-at-home-tunnel.service` |
| `mcp-bg-<name>` | `agy-at-home-bg-<name>` |
| `gemini-display.service` (headless guide) | `agy-at-home-display.service` |
| `fatypc-activity-log.patch` | Removed; activity logging is built into `server/server.py` |

### Agent and bridge settings

Set in `~/.config/agy-at-home/config` or the environment. See [config.example](../config.example).

| Old | New |
|---|---|
| `NEON_ACP_CONFIG` | `AGY_AT_HOME_CONFIG` |
| `NEON_ACP_PATH` | `AGY_AT_HOME_PATH` |
| `NEON_ACP_STATE` (+ `NEON_ACP_ACTIVE`) | `AGY_AT_HOME_CACHE` (active markers are in `<cache>/active`) |
| `NEON_ACP_ASK` | `AGY_AT_HOME_BRIDGE` |
| `NEON_ACP_FATYPC_UNIT` | `AGY_AT_HOME_SERVER_UNIT` |
| `NEON_ACP_FATYPC_DIR` | `AGY_AT_HOME_SERVER_DIR` |
| *(new)* | `AGY_AT_HOME_SERVER_ENV` |
| `NEON_ACP_ACTIVITY` | `AGY_AT_HOME_ACTIVITY` |
| `NEON_ACP_TIMEOUT` | `AGY_AT_HOME_TIMEOUT` |
| `NEON_ACP_WINDOW` | `AGY_AT_HOME_WINDOW` |
| `GEMINI_ACCOUNT` | `AGY_AT_HOME_ACCOUNT` |
| `GEMINI_APP_NAME` | `AGY_AT_HOME_CONNECTOR` |
| `GEMINI_CDP_PORT`, `NEON_ACP_CDP_PORT` | `AGY_AT_HOME_CDP_PORT` |
| `GEMINI_CHROME` | `AGY_AT_HOME_BROWSER` |
| `GEMINI_CHROME_PROFILE` | `AGY_AT_HOME_BROWSER_PROFILE` |
| `GEMINI_CHROME_ARGS` | `AGY_AT_HOME_BROWSER_ARGS` |
| `GEMINI_DISPLAY` | `AGY_AT_HOME_DISPLAY` |
| `GEMINI_AGENT_BROWSER`, `NEON_ACP_BROWSER` | `AGY_AT_HOME_AGENT_BROWSER` |
| `GEMINI_STRIP_PROXY` | `AGY_AT_HOME_STRIP_PROXY` |

### Server settings

Set in `~/.config/agy-at-home/server.env`. See [docs/server.md](server.md#configuration).

| Old | New |
|---|---|
| `FATYPC_HIDDEN` | `AGY_AT_HOME_HIDDEN` |
| `FATYPC_READONLY` | `AGY_AT_HOME_READONLY` |
| `FATYPC_WRITABLE` | `AGY_AT_HOME_WRITABLE` |
| `PUBLIC_URL`, `PORT`, `ACCESS`, `WORKSPACE`, `ALLOW_NETWORK`, `STATE_DIR`, `PATH` | Unchanged (`STATE_DIR` now defaults to `~/.local/state/agy-at-home`) |

### T3 Code provider snippet

Old entry in `~/.t3/userdata/settings.json`:

```json
"gemini-neon": {
  "driver": "acpRegistry",
  "displayName": "Gemini Neon",
  "enabled": true,
  "config": { "source": "local", "commandPath": "/home/you/.local/bin/neon-acp", "commandArgs": [] }
}
```

New entry (run `agy-at-home config t3` to print the exact block for your machine):

```json
"agy-at-home": {
  "driver": "acpRegistry",
  "displayName": "AGY at Home",
  "enabled": true,
  "config": { "source": "local", "commandPath": "/usr/local/bin/agy-at-home", "commandArgs": ["acp"] }
}
```

## Migration steps

### 1. Stop and disable the old services

```bash
systemctl --user disable --now fatypc.service fatypc-tunnel.service 2>/dev/null || true
```

Close any browser window using `~/.config/fatypc/chrome-profile`.

### 2. Clone and run the new installer

```bash
git clone https://github.com/Wizhill05/agy-at-home.git ~/agy-at-home
cd ~/agy-at-home
./install.sh --server https://mcp.yourdomain.com
# if you used a Cloudflare tunnel config:
# ./install.sh --server https://mcp.yourdomain.com full --tunnel ~/.cloudflared/fatypc.yml
```

Use `PREFIX=~/.local ./install.sh ...` if you prefer a no-sudo install. If you had custom `FATYPC_HIDDEN`, `FATYPC_READONLY`, `FATYPC_WRITABLE` or `PORT` settings in `~/.config/fatypc/env`, copy them to `~/.config/agy-at-home/server.env` under their new names.

### 3. Keep your connector login (or re-add the connector)

To keep your existing connector working without re-authenticating in the Gemini web app:

```bash
mkdir -p ~/.local/state/agy-at-home
cp ~/fatypc/state/passphrase ~/fatypc/state/oauth.json ~/.local/state/agy-at-home/
chmod 600 ~/.local/state/agy-at-home/passphrase ~/.local/state/agy-at-home/oauth.json
agy-at-home server restart
```

If your connector in the Gemini web app is still named **Fatypc**, either rename it to **AGY at Home** or set `AGY_AT_HOME_CONNECTOR=Fatypc` in `~/.config/agy-at-home/config`.

If you prefer a fresh login instead, skip the copy, remove the old connector in the Gemini web app, and add **AGY at Home** using the new passphrase printed by `agy-at-home server passphrase`.

### 4. Move your browser profile and agent config

To keep your Google sign-in without signing in again:

```bash
mv ~/.config/fatypc/chrome-profile ~/.config/agy-at-home/browser-profile
```

Then copy any settings you had in `~/.config/neon-acp/config` into `~/.config/agy-at-home/config` using the new `AGY_AT_HOME_*` names from the table above.

### 5. Re-point your ACP client

Run `agy-at-home config t3` (or `agy-at-home config zed`), replace the old `gemini-neon` entry in your client's settings with the new `agy-at-home` entry, and restart the client.

### 6. Update scripts and skills

- Replace `ask-gemini` with `agy-at-home bridge` (same flags) or `agy-at-home ask`.
- Replace `gemini-inbox` with `agy-at-home-inbox`.
- Replace `.gemini/` references with `.agy-at-home/`.
- Replace model names `neon` and `hydrogen` with `deep` and `fast` (the bridge still accepts `neon` and `hydrogen` as hidden aliases, but `agy-at-home ask` and ACP use `deep` and `fast`).
- Replace `NEON_ACP_*` and `GEMINI_*` environment variables with their `AGY_AT_HOME_*` equivalents.

### 7. Verify

```bash
agy-at-home doctor
agy-at-home doctor --live
```

### 8. Delete the old files

Once `agy-at-home doctor --live` passes:

```bash
rm -f ~/.local/bin/neon-acp
sudo rm -f /usr/local/bin/ask-gemini /usr/local/bin/gemini-inbox
rm -rf ~/.config/neon-acp ~/.config/fatypc ~/.cache/neon-acp
rm -f ~/.config/systemd/user/fatypc.service ~/.config/systemd/user/fatypc-tunnel.service
systemctl --user daemon-reload
# remove the old clones when you no longer need them:
# rm -rf ~/neon-acp ~/fatypc
```

See [docs/setup.md](setup.md) if any check in `agy-at-home doctor` fails.
