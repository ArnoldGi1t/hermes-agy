# Hermes Agent Integration (Tailscale Required)

AGY at Home integrates with **Hermes Agent** (Nous Research) in two complementary ways, reusing the exact same turn runner (`agy_at_home/runner.py`), browser bridge (`agy_at_home/bridge.py`), session persistence (`~/.cache/agy-at-home/sessions/`), and sandboxed local MCP server (`server/server.py`) that power T3 Code, Zed, and `agy-at-home ask`:

1. **Primary Model Mode (`agy-at-home openai-proxy`)**: Run a local OpenAI-compatible HTTP proxy on `http://127.0.0.1:8792/v1` and point Hermes's `model:` (`provider: "custom"`) at it so AGY at Home answers all your Hermes questions directly (no external API key or free-tier router model needed).
2. **MCP Tool Mode (`agy-at-home hermes-mcp`)**: Connect AGY at Home under `mcp_servers:` in `~/.hermes/config.yaml` (local stdio or remote SSH over Tailscale) so Hermes keeps its own router model and delegates coding/research tasks to `mcp__agy_at_home__web_ai_*` tools.

You can use either mode on its own or enable both together.

**Tailscale + Tailscale Funnel is mandatory** for this integration:
- Google's Gemini web app runs in Google's cloud and cannot reach private tailnet IPs (`100.x.y.z`), so **Tailscale Funnel** (`https://<machine>.<tailnet>.ts.net/mcp`) is required for the `gemini.google.com → local MCP server` leg.
- If Hermes Agent runs on a separate machine from the browser/bridge host, Hermes connects over **SSH on your private Tailscale tailnet** — the bridge, CDP port (`9226`), local MCP server (`127.0.0.1:8791`), and OpenAI proxy (`127.0.0.1:8792`) are never exposed publicly.

## Architecture

```text
Hermes Agent
  ├── Primary Model Mode (OpenAI HTTP): http://127.0.0.1:8792/v1 ──▶ agy-at-home openai-proxy
  └── MCP Tool Mode (JSON-RPC stdio / Tailscale SSH) ──────────────▶ agy-at-home hermes-mcp
                                                                           │
                                                                           ▼
                                     agy_at_home/runner.py ──▶ agy_at_home/bridge.py ──▶ CDP / Ardia ──▶ gemini.google.com
                                       ▲                                                                       │ tool calls
                                       │ tails activity.jsonl                                                  ▼
                                       └────────────── server/server.py (127.0.0.1:8791) ◀── Tailscale Funnel (https://<host>.ts.net/mcp)
                                                                  │ answers via `agy-at-home-inbox`
```

## Let an LLM Set It Up For You

Paste this prompt into any coding agent (Claude Code, Codex, opencode, etc.) on your Linux machine. This prompt installs directly from `https://github.com/ArnoldGi1t/hermes-agy`:

```text
Set up AGY at Home with Hermes Agent integration on this Linux machine. Follow these steps in order. Do only what they say.

1. Install AGY at Home from the fork (allow at least 10 minutes):
   cd ~ && (test -d agy-at-home || git clone https://github.com/ArnoldGi1t/hermes-agy.git agy-at-home) && cd agy-at-home && git pull --ff-only && AGY_AT_HOME_AGENT=1 ./install.sh --yes
   - Exit 0: go to step 2.
   - Exit 10: show the user the command it printed, ask them to run it in their own terminal, wait until they say done, then go to step 2.
   - Any other exit: show the user the output and stop.

2. Run guided agent setup (allow at least 5 minutes):
   agy-at-home setup --agent
   - Exit 10: show the user the command under "Tell the user", ask them to run it in their own terminal, wait until they say done, then repeat step 2.
   - Exit 11: copy every line from "Tell the user" to the end of the block word for word, wait until they say done, then repeat step 2.
   - Exit 12: run `agy-at-home doctor --hermes`, show the user its output, and stop.
   - Exit 0: go to step 3.
   - Any other exit: show the user the output and stop.

3. Verify Tailscale Funnel and Hermes readiness:
   agy-at-home doctor --hermes
   - If Tailscale Funnel or PUBLIC_URL fails, show the exact fix commands printed by `doctor --hermes` for the user to run in their own terminal, wait until they say done, and re-run `agy-at-home doctor --hermes`.

4. Install the Hermes skill:
   mkdir -p ~/.hermes/skills/agy-at-home-hermes && cp ~/agy-at-home/skills/agy-at-home-hermes/SKILL.md ~/.hermes/skills/agy-at-home-hermes/SKILL.md

5. Ask the user which Hermes mode they want (or both):
   - Primary Model Mode (`openai-proxy`): configure `~/.hermes/config.yaml` with:
       model:
         default: "best"
         provider: "custom"
         api_key: "agy-at-home-local"
         base_url: "http://127.0.0.1:8792/v1"
       auxiliary:
         title_generation:
           model_upgrade_enabled: false
         background_review:
           enabled: false
     and create + enable a systemd user service `~/.config/systemd/user/agy-at-home-openai-proxy.service` running `agy-at-home openai-proxy --host 127.0.0.1 --port 8792 --model best`.
   - MCP Tool Mode (`hermes-mcp`): run `agy-at-home config hermes` and merge the `mcp_servers.agy_at_home` block into `~/.hermes/config.yaml` without overwriting other settings.

6. Verify everything works:
   - Run `hermes config check` (must pass).
   - If MCP Tool Mode is enabled, run `hermes mcp test agy_at_home` (must discover 5 tools: `web_ai_ask`, `web_ai_status`, `web_ai_cancel`, `web_ai_sessions`, `web_ai_health`).
   - If Primary Model Mode is enabled, run `curl -s http://127.0.0.1:8792/health` and `curl -s http://127.0.0.1:8792/v1/models` (both must return JSON with `ok: true` and the 5 model presets).
   - Show the user the verification results and tell them to start `hermes` (or run `/reload-mcp` if already open).

Rules:
- Never run `agy-at-home setup` without `--agent`.
- Never run any command with `sudo` yourself; give the exact `sudo` command to the user.
- Never edit files under `~/.config/agy-at-home/` by hand.
- Never show, ask for, or guess passphrases or OAuth tokens.
- If the same exit code repeats 3 times in a row with the same message, show the user the output and stop.
```

---

## 1. Tailscale + Funnel Prerequisites

1. Install Tailscale and enable the daemon:
   ```bash
   sudo systemctl enable --now tailscaled
   tailscale up
   ```
2. In your [Tailscale Admin Console](https://login.tailscale.com/admin/dns):
   - Enable **MagicDNS**
   - Enable **HTTPS Certificates**
   - Enable **Funnel** in your tailnet ACL policy (Tailscale prompts you with a one-click approval link if Funnel is not yet enabled).
3. Allow your user to manage Tailscale without `sudo` and enable Funnel for your local MCP server port (default `8791`):
   ```bash
   sudo tailscale set --operator=$USER
   tailscale funnel --bg 8791
   ```
4. Verify your MagicDNS hostname and Funnel rule:
   ```bash
   tailscale status --json | jq -r '.Self.DNSName'
   tailscale funnel status
   ```
5. Ensure `~/.config/agy-at-home/server.env` has `PUBLIC_URL=https://<machine>.<tailnet>.ts.net` (no trailing `/mcp`) matching your Tailscale Funnel hostname, then restart the server:
   ```bash
   agy-at-home server restart
   ```

> Hermes health and `agy-at-home doctor --hermes` **do not** fall back to Cloudflare Tunnel, ngrok, or quick tunnels. Tailscale + Funnel must be active and match `PUBLIC_URL`.

## 2. One-Time Gemini Connector Setup

Requirements: a personal Google account (18+, US, **Gemini Apps History** on, language **English**).

Open `https://gemini.google.com/u/<n>/customize/connectors` in the AGY at Home browser (`agy-at-home browser open`) and complete the 6 screens:

1. Click **+** (**Create custom app**) at the top right.
2. **MCP Server URL**: enter `https://<machine>.<tailnet>.ts.net/mcp`, then click **Next**.
3. Tick **"I understand and accept…"**, then click **Connect**.
4. Google: **"Link your Google Account and …"** — click **Agree and continue**.
5. **"Authorize AGY at Home"** page from your machine: enter the passphrase from `agy-at-home server passphrase`, then click **Authorize**.
6. **"Save your custom app"**: set **App name** to **AGY at Home**, then click **Connect**.

## 3. Configure Hermes Agent (`~/.hermes/config.yaml`)

### Mode A: Use AGY at Home as Hermes's Primary Model (`openai-proxy`)

`agy-at-home openai-proxy` starts a local OpenAI-compatible HTTP server (`POST /v1/chat/completions`, `GET /v1/models`, `GET /health`) on `127.0.0.1:8792` that routes every Hermes chat turn through `agy_at_home.runner.run_turn()` using an isolated workspace (`~/.hermes/agy-proxy-workspace` by default) and keeps multi-turn conversations in the same session.

1. Start the proxy in your shell (or run it as a systemd user service below):
   ```bash
   agy-at-home openai-proxy --host 127.0.0.1 --port 8792 --model best
   ```
   Optional persistent systemd user unit (`~/.config/systemd/user/agy-at-home-openai-proxy.service`):
   ```ini
   [Unit]
   Description=AGY at Home OpenAI-compatible proxy for Hermes Agent
   After=network.target

   [Service]
   ExecStart=/usr/local/bin/agy-at-home openai-proxy --host 127.0.0.1 --port 8792 --model best
   Restart=on-failure
   RestartSec=3

   [Install]
   WantedBy=default.target
   ```
   Enable and start it:
   ```bash
   systemctl --user daemon-reload
   systemctl --user enable --now agy-at-home-openai-proxy
   ```

2. Point Hermes's `model:` block in `~/.hermes/config.yaml` at the local proxy, and disable Hermes's post-turn background model calls so it doesn't spawn unprompted browser sessions:
   ```yaml
   model:
     default: "best"
     provider: "custom"
     api_key: "agy-at-home-local"
     base_url: "http://127.0.0.1:8792/v1"

   auxiliary:
     title_generation:
       model_upgrade_enabled: false
     background_review:
       enabled: false
   ```

3. Start Hermes (`hermes`). You can switch model presets inside Hermes with `/model fast`, `/model deep`, `/model code`, `/model best`, or `/model auto`.

> **Note on Hermes background calls (`title_generation` / `background_review`):** By default, Hermes sends a background `session_title` JSON-schema request after turns (and a `background_review` fork periodically). `agy-at-home openai-proxy` intercepts `session_title` requests and answers them locally in-process without opening a browser session, and setting `model_upgrade_enabled: false` and `background_review.enabled: false` above prevents Hermes from sending those background requests altogether.

### Mode B: Use AGY at Home as an MCP Tool Server (`hermes-mcp`)

#### Same machine (local stdio)

Print the ready-to-paste config snippet:
```bash
agy-at-home config hermes
```

Add it to `~/.hermes/config.yaml`:
```yaml
mcp_servers:
  agy_at_home:
    command: "agy-at-home"
    args: ["hermes-mcp"]
    timeout: 3600
```

#### Different machine (SSH over Tailscale)

Print the remote Tailscale SSH snippet:
```bash
agy-at-home config hermes --remote <user>@<machine>.<tailnet>.ts.net
```

Add it to `~/.hermes/config.yaml` on the Hermes host:
```yaml
mcp_servers:
  agy_at_home:
    command: "ssh"
    args: ["-o", "BatchMode=yes", "<user>@<machine>.<tailnet>.ts.net", "agy-at-home", "hermes-mcp"]
    timeout: 3600
```

This keeps CDP (`127.0.0.1:9226`) and the local MCP server (`127.0.0.1:8791`) strictly loopback-only on the bridge host, encrypted and ACL-enforced by Tailscale.

#### Install the Hermes Skill (Optional)

```bash
mkdir -p ~/.hermes/skills/agy-at-home-hermes
cp skills/agy-at-home-hermes/SKILL.md ~/.hermes/skills/agy-at-home-hermes/SKILL.md
```

## 4. Exposed MCP Tools

Once loaded (run `/reload-mcp` in Hermes if already running), Hermes auto-discovers and registers:

| Tool | Purpose |
|---|---|
| `mcp__agy_at_home__web_ai_ask` | Run a prompt in `cwd` (`model`, `session_id`, `task`, `wait_seconds`). If `wait_seconds` expires before completion, returns `{status: "running", job_id, session_id, progress_tail}` instead of timing out. |
| `mcp__agy_at_home__web_ai_status` | Poll a running `job_id` (supports `wait_seconds` up to 60s) for live progress, tool calls from `activity.jsonl`, and final `answer`. Omit `job_id` to list jobs. |
| `mcp__agy_at_home__web_ai_cancel` | Cancel an active run by `job_id` or `session_id`, terminate the bridge cleanly, and close the browser tab. |
| `mcp__agy_at_home__web_ai_sessions` | List saved sessions from `~/.cache/agy-at-home/sessions/` (`session_id`, `cwd`, `model`, `chat_url`, `turn_count`). |
| `mcp__agy_at_home__web_ai_health` | Check Tailscale + Funnel status, local & public MCP reachability, browser/CDP status, active account, default model, and connector name. |

## 5. Verification

Run the Hermes-specific doctor checks:
```bash
agy-at-home doctor --hermes
```

Validate Hermes config:
```bash
hermes config check
```

If using **Primary Model Mode (`openai-proxy`)**, check the proxy endpoints:
```bash
curl -s http://127.0.0.1:8792/health
curl -s http://127.0.0.1:8792/v1/models
```

If using **MCP Tool Mode (`hermes-mcp`)**, test the MCP connection from Hermes:
```bash
hermes mcp test agy_at_home
```

Run a harmless read-only test prompt from Hermes (or via `agy-at-home doctor --live`):
> Call `mcp__agy_at_home__web_ai_ask` with `prompt: "Read-only connectivity test: do not modify any files; reply with OK."`, `cwd: "/tmp"`, `model: "fast"`, `task: false`, `wait_seconds: 120`.

## 6. Security Notes

- `server/server.py` continues to run commands inside `bubblewrap` with `no_new_privs`, hiding `server/`, `STATE_DIR`, `~/.config/agy-at-home`, and `~/.cloudflared`.
- The CDP port (`9226`), `agent-browser` daemon, and OpenAI proxy (`8792`) remain bound strictly to `127.0.0.1` — never expose them to `0.0.0.0` or the public internet.
- **Known limit in `ACCESS=full` mode** (see [docs/server.md](server.md#security)): commands run by the web AI share `127.0.0.1` with the browser CDP port. For unattended Hermes automation, prefer sandboxed mode (`WORKSPACE=/path` in `server.env`) or a dedicated VM/user account.

## 7. Troubleshooting

| Exit / Symptom | Cause | Fix |
|---|---|---|
| Exit `1` | Timeout, browser error, or Google account mismatch | Run `agy-at-home browser open` to verify Google sign-in, then `agy-at-home doctor --hermes`. |
| Exit `3` | Gemini reported no tools after a retry (connector off, quota, or server restarted) | Check `web_ai_health` and `agy-at-home server status`; verify the **AGY at Home** connector is enabled in Gemini. |
| Exit `5` | Requested model/mode unavailable on this account's plan | Use `model: "best"` (adapts automatically) or `model: "auto"`. |
| Exit `6` | Connector missing from Gemini's `@` menu | Run `agy-at-home connector` and re-add `https://<machine>.<tailnet>.ts.net/mcp` in Gemini Connectors. |
| Exit `7` | Usage limit reached | Wait for the account's Gemini quota to reset or switch accounts (`agy-at-home account use EMAIL`). |
| Exit `8` | Local MCP server or Tailscale Funnel is down | Run `sudo systemctl enable --now tailscaled`, `tailscale up`, `tailscale funnel --bg 8791`, and `agy-at-home server restart`. |
| `tailscale funnel status` says access denied | Non-root user lacks Tailscale operator permission | Run `sudo tailscale set --operator=$USER` in your own terminal. |
| `PUBLIC_URL` mismatch in `doctor --hermes` | `server.env` still points to an old host or non-Tailscale tunnel | Set `PUBLIC_URL=https://<machine>.<tailnet>.ts.net` in `~/.config/agy-at-home/server.env` and run `agy-at-home server restart`. |
| `active_run_conflict` from `web_ai_ask` | Another run is already active in the same `cwd` | Poll `web_ai_status` for the active `job_id`, or cancel it with `web_ai_cancel`. |
| Unprompted extra browser sessions / `title_generation` timeouts | Hermes sent a background `session_title` or `background_review` call to `openai-proxy` | Update to the latest `openai-proxy` (which handles `session_title` locally), restart `agy-at-home-openai-proxy.service`, and set `auxiliary.title_generation.model_upgrade_enabled: false` and `auxiliary.background_review.enabled: false` in `~/.hermes/config.yaml`. |
