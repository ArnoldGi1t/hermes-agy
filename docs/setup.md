# Setting up AGY at Home

This guide takes a fresh Linux machine to a working **AGY at Home** setup in your terminal and ACP client.

Everything lives in one repo (`Wizhill05/agy-at-home`), with four parts that build on each other:

```
 agy-at-home ask (terminal) ─┐
                             ├─▶ runner ──runs──▶ bridge ──CDP──▶ browser ──▶ gemini.google.com
 ACP client ──▶ agy-at-home acp ─┘    ▲                                              │ tool calls
                                      │ tails activity.jsonl                         ▼
                                      └────────── server (MCP) ◀── public https URL ◀┘
                                                       │ answers via agy-at-home-inbox
```

| Part | What it does | Location |
|---|---|---|
| **MCP server** | Gives the model file and shell tools on this machine and logs tool activity | `server/` |
| **Custom connector** | Connects your Google account in the Gemini web app to your MCP server | You, in the Gemini web app |
| **Browser + bridge** | Drives `gemini.google.com` over CDP via `agent-browser` and a Chromium-based browser | `agy_at_home/bridge.py`, npm |
| **Agent + CLI** | Provides `agy-at-home setup`, `ask`, `acp`, `doctor`, `config` and `server` | `agy_at_home/`, `bin/` |

## Before you start

You need:

- **A Linux machine with systemd.** A VM or spare machine is best: in full mode, the model can do anything your user account can do. Read [Security in docs/server.md](server.md#security). macOS and Windows are not supported because the server needs systemd and `bubblewrap`.
- **A Google account that supports custom connectors.** Per Google's requirements for Gemini custom connectors:
  - Personal Google account (not a Google Workspace work or school account)
  - Age 18+
  - Located in the US
  - **Gemini Apps Activity / History** turned on
  - Language set to **English**
- **A stable public HTTPS URL pointing at this machine.** Google's servers connect to your MCP server over HTTPS, so `localhost` is not enough. **Tailscale Funnel** is the easiest free option (`https://<machine>.<tailnet>.ts.net`).
- **A Chromium-based browser** (Chrome, Chromium, Brave, Edge or Vivaldi). Firefox and Safari do not work.
- **An ACP client** (optional if you only use `agy-at-home ask`): [T3 Code](https://github.com/pingdotgg/t3code) (tested) or [Zed](https://zed.dev/docs/ai/external-agents).

### Plans

- **Paid Google AI plan:** gives you `deep` ("Deeper analysis"), `fast` ("Everyday help"), `auto`, and **Task mode** (the default). `code` ("Code & complex work") only works on plans that include it; `agy-at-home bridge --probe` shows what your account has.
- **Free Google account (no paid plan):** only **Auto** mode is available and there is no Task mode. AGY at Home still works with `-m auto`. `agy-at-home setup` detects this automatically and saves `AGY_AT_HOME_MODEL=auto` in `~/.config/agy-at-home/config`.

## Guided setup (recommended)

Clone the repo and run `./install.sh`:

```bash
git clone https://github.com/Wizhill05/agy-at-home.git ~/agy-at-home
cd ~/agy-at-home
./install.sh
```

`./install.sh` installs the package and CLI root-owned into `/usr/local` (or into `~/.local` with `PREFIX=~/.local ./install.sh`), records `AGY_AT_HOME_SERVER_DIR`, and offers to launch **`agy-at-home setup`** right away.

`agy-at-home setup` walks you through all 8 steps on screen:

1. **Requirements** — checks Python 3.10+, Node.js 18+, `agent-browser`, `uv`, `bubblewrap`, systemd user session, and a Chromium-based browser, printing exact install commands for anything missing.
2. **Access mode** — full access (default; recommended on a VM) or a single sandbox folder.
3. **Public URL** — **Tailscale Funnel** (recommended), Cloudflare named tunnel, ngrok static domain, your own reverse proxy, or a temporary Cloudflare quick tunnel.
4. **MCP server** — runs `server/install.sh`, verifies local and public `/health`, and offers `sudo loginctl enable-linger $USER`.
5. **Google sign-in** — starts the bridge browser, walks you through signing in (including VNC instructions on headless machines), verifies the account, and saves `AGY_AT_HOME_ACCOUNT`.
6. **Plan check** — inspects available modes and Task mode, and saves `AGY_AT_HOME_MODEL` (`deep` or `auto`).
7. **Connector** — prints the exact connector URL, MCP Server URL, passphrase, and steps in Gemini, then watches your server's OAuth store until Gemini connects and verifies the connector name.
8. **Live test** — runs the end-to-end check (`agy-at-home doctor --live`) and prints next steps.

### Resuming and flags

Press **Ctrl+C** at any point — progress is saved after every step in `~/.config/agy-at-home/setup.json` (mode `600`). Re-running `agy-at-home setup` checks completed steps and picks up right where you left off.

```bash
agy-at-home setup                # start or resume guided setup
agy-at-home setup --status       # show which steps are done vs pending
agy-at-home setup --from server  # redo from a specific step (name or number 1-8)
agy-at-home setup --restart      # forget saved answers and start over
agy-at-home setup --yes          # accept safe defaults (still pauses for human-only steps)
```

Both `./install.sh` and `server/install.sh` are idempotent and safe to interrupt and re-run.

## Register with your ACP client

Once setup finishes, print the snippet for your editor with your installed path filled in:

```bash
agy-at-home config t3    # add under "providerInstances" in ~/.t3/userdata/settings.json, then restart T3 Code
agy-at-home config zed   # add under "agent_servers" in ~/.config/zed/settings.json
```

For any other ACP client, run `/usr/local/bin/agy-at-home acp` over stdio. ACP clients often launch agents with a shorter `PATH` and fewer environment variables than your terminal; if `agy-at-home doctor` passes in your terminal but the client fails, set `AGY_AT_HOME_PATH` and `AGY_AT_HOME_DISPLAY` in `~/.config/agy-at-home/config`.

## Troubleshooting

Logs to check:

- Agent and ACP calls: `~/.cache/agy-at-home/agent.log`
- MCP server: `agy-at-home server logs` (or `journalctl --user -u agy-at-home-server -n 100`)
- Browser startup: `~/.cache/agy-at-home/browser.log`

| Symptom | Likely cause | Fix |
|---|---|---|
| AGY at Home does not show up in the client | Wrong `commandPath` or `commandArgs`, or client was not restarted | Run `agy-at-home config t3` (or `zed`), check `commandArgs` is `["acp"]`, restart client, check `agent.log` for `initialize` |
| Browser fails to start (exit 1) | No display, wrong browser binary, or profile is open in another browser | Close other browsers using that profile; set `AGY_AT_HOME_DISPLAY` or `AGY_AT_HOME_BROWSER`; read `~/.cache/agy-at-home/browser.log` |
| Account mismatch error | Signed-in account does not match `AGY_AT_HOME_ACCOUNT` | Sign in to the right account or run `agy-at-home setup --from sign_in` |
| Web app shows a sign-in page | Profile was never signed in, or Google session expired | Run `agy-at-home setup --from sign_in` |
| Exit 3 (no tools) | Connector not attached, server unreachable, or tool-call quota reached | Check `@AGY` appears in a chat and matches `AGY_AT_HOME_CONNECTOR`; run `agy-at-home doctor`; otherwise wait for quota reset |
| Exit 5 (model unavailable) | Requested model is not available on this Google account's plan | Use `-m auto` or set `AGY_AT_HOME_MODEL=auto` in `~/.config/agy-at-home/config` |
| Exit 6 (connector missing) | Connector name not found in Gemini's `@` menu | Run `agy-at-home setup --from connector` or update `AGY_AT_HOME_CONNECTOR` |
| Exit 7 (usage limit) | Gemini usage quota reached for this account/model | Wait for quota reset or try another model (`-m fast` or `-m auto`) |
| Exit 8 (server or tunnel down) | Local MCP server or public tunnel is unreachable | Run `agy-at-home server status` and `agy-at-home doctor` |
| Turn hangs until timeout | Connector waiting for an "Allow" click, or `agy-at-home-inbox` not on server `PATH` | Set the app's **Available actions** to **Allow** (Customize → Connectors → Custom apps); check `agy-at-home doctor` for `agy-at-home-inbox` on server `PATH` |
| Works in terminal, fails in ACP client | Client has a shorter `PATH` or no `DISPLAY` | Set `AGY_AT_HOME_PATH` and `AGY_AT_HOME_DISPLAY` in `~/.config/agy-at-home/config` |
| Passphrase rejected on connector login | Typo, or rate limit triggered | Run `agy-at-home server passphrase` to check; wait 15 minutes after repeated failures |

## Updating

```bash
cd ~/agy-at-home
git pull
./install.sh
agy-at-home server restart
```

If server dependencies changed in `server/pyproject.toml`, run `(cd server && uv sync)` before restarting the server.

## Uninstall

```bash
agy-at-home server stop                          # stops and disables server and tunnel units
sudo rm -rf /usr/local/lib/agy-at-home /usr/local/bin/agy-at-home /usr/local/bin/agy-at-home-inbox
# if installed with PREFIX=~/.local instead:
# rm -rf ~/.local/lib/agy-at-home ~/.local/bin/agy-at-home ~/.local/bin/agy-at-home-inbox
rm -rf ~/.config/agy-at-home ~/.cache/agy-at-home ~/.local/state/agy-at-home
```

Remove the `agy-at-home` entry from your ACP client's settings and remove the **AGY at Home** connector in the Gemini web app's settings.

## Let your coding agent do it

Paste this into Claude Code, Codex or another coding agent that can run shell commands on the machine:

```text
Set up AGY at Home on this machine so I can use the Gemini web app as a coding agent from the
terminal and my ACP client. Follow https://github.com/Wizhill05/agy-at-home/blob/main/docs/setup.md.

- Run `./install.sh` first, then check progress with `agy-at-home setup --status` and
  `agy-at-home doctor` as you go.
- Stop and ask me whenever a step needs a human: choosing the public URL / domain, signing in to
  Google in the browser, adding the connector in the Gemini web app, and anything that needs sudo.
- Back up every ACP client settings file before editing it.
- Finish with `agy-at-home doctor --live`, then report what you installed, every file you changed,
  and the doctor and live-test results.
```

---

## Manual setup reference

Use this section if you prefer to run every step by hand instead of `agy-at-home setup`.

### 1. Packages

Debian or Ubuntu:

```bash
sudo apt install git bubblewrap python3 nodejs npm
curl -LsSf https://astral.sh/uv/install.sh | sh     # uv, for the MCP server (Python 3.12+)
npm install -g agent-browser                        # needs Node.js 18+
```

### 2. Public URL

Pick how the internet reaches `127.0.0.1:8791` on this machine. The URL must stay the same across restarts because the web app stores it with the connector.

| Option | Needs | URL looks like |
|---|---|---|
| **Tailscale Funnel** (recommended) | A Tailscale account (free) | `https://<machine>.<tailnet>.ts.net` |
| **Cloudflare named tunnel** | A domain on Cloudflare (free plan works) | `https://mcp.yourdomain.com` |
| **ngrok** with a static domain (less tested) | An ngrok account (free static domain) | `https://<name>.ngrok-free.app` |
| Reverse proxy on a server you own | A server and a domain | Your choice |
| Cloudflare quick tunnel (`trycloudflare.com`) | Nothing (testing only — URL changes on every restart) | `https://<random>.trycloudflare.com` |

- **Tailscale Funnel:** run `tailscale funnel --bg 8791` (run `sudo tailscale set --operator=$USER` once if asked for operator rights).
- **Cloudflare named tunnel:** commands are in [docs/server.md](server.md#getting-a-public-url).
- **ngrok static domain:** run `ngrok config add-authtoken <token>` and pass `--ngrok <domain>` to `server/install.sh`.

### 3. Install package and server

```bash
cd ~/agy-at-home
./install.sh --server https://your-host.ts.net
# with a Cloudflare tunnel config:
# ./install.sh --server https://mcp.yourdomain.com full --tunnel ~/.cloudflared/agy-at-home.yml
# with an ngrok static domain:
# ./install.sh --server https://name.ngrok-free.app full --ngrok name.ngrok-free.app
agy-at-home server status
```

Run `sudo loginctl enable-linger $USER` once so the server starts at boot without you logged in. Use a folder path instead of `full` for sandboxed mode (`./install.sh --server <url> ~/projects`).

### 4. Browser and Google sign-in

The bridge drives the Gemini web app over CDP using a dedicated profile (`~/.config/agy-at-home/browser-profile`) on port `9226`.

| Browser | Works? | Setting |
|---|---|---|
| Google Chrome | Yes, tested | None; found automatically |
| Chromium from your distro's package | Yes | None; found automatically |
| Chromium as a Snap (Ubuntu default) | Yes, with one change | Set `AGY_AT_HOME_BROWSER_PROFILE=~/agy-at-home-browser` in `~/.config/agy-at-home/config`, or install Chrome's `.deb` |
| Brave, Edge, Vivaldi, Opera | Should work (Chromium-based), untested | `AGY_AT_HOME_BROWSER=/usr/bin/brave-browser` (or that browser's path) |
| Firefox, Safari | No | Do not support CDP |

#### Headless server (virtual display + VNC)

```bash
sudo apt install xvfb x11vnc
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/agy-at-home-display.service <<'EOF'
[Unit]
Description=Virtual display :99 for AGY at Home browser

[Service]
ExecStart=/usr/bin/Xvfb :99 -screen 0 1400x1000x24 -nolisten tcp
Restart=always

[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
systemctl --user enable --now agy-at-home-display
```

Add `AGY_AT_HOME_DISPLAY=:99` to `~/.config/agy-at-home/config`. To view `:99` for sign-in over SSH:

```bash
# on the server
x11vnc -display :99 -localhost -nopw -once &
# on your own computer
ssh -L 5900:127.0.0.1:5900 you@your-server
# then point a VNC viewer at localhost:5900
```

#### Sign in to Google

Start the browser **without** the debugging port once to sign in:

```bash
google-chrome --user-data-dir="$HOME/.config/agy-at-home/browser-profile" https://gemini.google.com
```

Sign in, then close the browser. Set `AGY_AT_HOME_ACCOUNT=you@gmail.com` in `~/.config/agy-at-home/config`.

### 5. Add the connector in Gemini

1. Open `https://gemini.google.com/u/<n>/customize/connectors` (Customize → Connectors; Google's help also calls it Settings → Connected Apps → "Add a custom app").
2. Click **+** (Create custom app) at the top right and enter the MCP Server URL `https://<your-host>/mcp`, then **Next**.
3. Tick "I understand and accept…" and click **Connect**.
4. Google asks to "Link your Google Account and … account" (named after your hostname): click **Agree and continue**.
5. On the "Authorize AGY at Home" page from your machine, enter the passphrase (`agy-at-home server passphrase`) and click **Authorize**.
6. "Save your custom app": name it **AGY at Home** (or set `AGY_AT_HOME_CONNECTOR` to the name you pick; case doesn't matter) and click **Connect**.
7. Optional, for unattended runs: under **Custom apps**, open the app and set **Available actions** ("Read only" and "Write / delete") to **Allow**. Otherwise Gemini asks before tool calls and the bridge clicks "Allow once" for you.

### 6. Verify

```bash
agy-at-home doctor
agy-at-home doctor --live
```
