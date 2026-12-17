# Setting up AGY at Home

This guide takes a fresh Linux machine to a working **AGY at Home** setup in your terminal and ACP client. Expect 30 to 60 minutes, most of it spent on the public URL and browser sign-in.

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
| **Agent + CLI** | Provides `agy-at-home ask`, `agy-at-home acp`, `doctor`, `config` and `server` | `agy_at_home/`, `bin/` |

You can install AGY at Home first (step 4) just to get `agy-at-home doctor`, then work through its checklist.

Steps marked **(you)** require a person: choosing a domain, adding the connector in the Gemini web app, or signing in to Google. A coding agent can run the rest. See [Let your coding agent do it](#let-your-coding-agent-do-it).

## Before you start

You need:

- **A Linux machine with systemd.** A VM or spare machine is best: in full mode, the model can do anything your user account can do. Read [Security in docs/server.md](server.md#security). macOS and Windows are not supported because the server needs systemd and `bubblewrap`.
- **A Google account where the Gemini web app has "Deeper analysis" and custom connectors.** Check at [gemini.google.com](https://gemini.google.com): the model picker should list "Deeper analysis", and Settings should include Connectors.
- **A stable public HTTPS URL pointing at this machine.** Google's servers connect to your MCP server over HTTPS, so `localhost` is not enough. See [Public URL](#public-url).
- **A Chromium-based browser** (Chrome, Chromium, Brave, Edge or Vivaldi). Firefox and Safari do not work. See [3. The browser](#3-the-browser).
- **An ACP client** (optional if you only use `agy-at-home ask`): [T3 Code](https://github.com/pingdotgg/t3code) (tested) or [Zed](https://zed.dev/docs/ai/external-agents).

## 1. Packages

Debian or Ubuntu:

```bash
sudo apt install git bubblewrap python3 nodejs npm
curl -LsSf https://astral.sh/uv/install.sh | sh     # uv, for the MCP server (Python 3.12+)
python3 --version                                   # needs 3.10 or newer
node --version                                      # needs 18 or newer
```

On other distributions, install the same packages with your package manager. Browser installation is in step 3.

Clone the repo:

```bash
git clone https://github.com/Wizhill05/agy-at-home.git ~/agy-at-home
cd ~/agy-at-home
```

## 2. The server

### Public URL

Pick how the internet reaches `127.0.0.1:8791` on this machine. The URL must stay the same across restarts because the web app stores it with the connector.

| Option | Needs | URL looks like |
|---|---|---|
| **Cloudflare named tunnel** (tested) | A domain on Cloudflare (free plan works) | `https://mcp.yourdomain.com` |
| **Tailscale Funnel** | A Tailscale account | `https://<machine>.<tailnet>.ts.net` |
| **ngrok** with a static domain | An ngrok account | `https://<name>.ngrok-free.app` |
| Reverse proxy on a server you own | A server and a domain | Your choice |

Cloudflare tunnel commands are in [docs/server.md](server.md#getting-a-public-url). For Tailscale Funnel, `tailscale funnel --bg 8791` is the whole setup. A `trycloudflare.com` quick tunnel works for a one-off test, but its URL changes on every restart and you would have to re-add the connector each time.

### Install

From the repo root, install both the agent and the server in one command (or run `server/install.sh` directly to set up only the server):

```bash
cd ~/agy-at-home
./install.sh --server https://mcp.yourdomain.com
# with a Cloudflare tunnel config so the tunnel runs as a systemd user service too:
# ./install.sh --server https://mcp.yourdomain.com full --tunnel ~/.cloudflared/agy-at-home.yml
agy-at-home server status        # service active, and /health answers
```

The installer prints a passphrase for the connector login (`agy-at-home server passphrase` or `server/run.sh passphrase` prints it again). Run `sudo loginctl enable-linger $USER` once if the server should start at boot without you logged in.

Use full mode (the default) when working across multiple repos. Sandboxed mode (`./install.sh --server <url> ~/projects`) restricts the model to one folder, so tasks only work inside that folder.

The server writes tool activity to `~/.local/state/agy-at-home/activity.jsonl` automatically. No patch is needed.

### Add the connector to Gemini (you)

1. Open [gemini.google.com](https://gemini.google.com) as the Google account you will use, then go to Settings -> Connectors (also at `gemini.google.com/u/<n>/customize/connectors`). Add a custom connector with the URL `https://mcp.yourdomain.com/mcp`.
2. A login page ("Authorize AGY at Home") served by your machine opens. Enter the passphrase.
3. Name the connector **AGY at Home**. You can pick another name, but then set `AGY_AT_HOME_CONNECTOR` in `~/.config/agy-at-home/config`.
4. Set its tools to **Always allow**. Otherwise the web app pauses on the first tool call waiting for a click.

Google changes the labels in Settings occasionally. Look for "Connectors", "Apps" or "Custom MCP".

## 3. The browser

The bridge drives the Gemini web app in a real browser over the Chrome DevTools Protocol (CDP). By default it launches its own browser with a dedicated profile (`~/.config/agy-at-home/browser-profile`) and debugging port `9226`, leaving your everyday browser untouched. Sign in to Google in that profile once.

| Browser | Works? | Setting |
|---|---|---|
| Google Chrome | Yes, tested | None; found automatically |
| Chromium from your distro's package | Yes | None; found automatically |
| Chromium as a Snap (Ubuntu default) | Yes, with one change | A Snap cannot use a hidden profile folder: set `AGY_AT_HOME_BROWSER_PROFILE=~/agy-at-home-browser` in `~/.config/agy-at-home/config` (the server reads it there and hides that folder from the model), or install Chrome's `.deb` |
| Brave, Edge, Vivaldi, Opera | Should work (Chromium-based), untested | `AGY_AT_HOME_BROWSER=/usr/bin/brave-browser` (or that browser's path) |
| Flatpak browsers | Untested; sandbox may block CDP or profile folder | Prefer a native package |
| Firefox, Safari | No | Do not support the CDP protocol `agent-browser` uses |

Settings go in `~/.config/agy-at-home/config` (created by `./install.sh`). See [config.example](../config.example).

Install Chrome on Debian or Ubuntu if you do not have a Chromium-based browser yet:

```bash
wget https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb
sudo apt install ./google-chrome-stable_current_amd64.deb
```

Then follow the section that matches your machine.

### Desktop Linux

You are logged in to a graphical desktop, so the browser already has a display. Go straight to [Sign in to Google](#sign-in-to-google).

One catch: ACP clients launched from a desktop menu sometimes do not inherit `DISPLAY`. If `agy-at-home doctor` passes in your terminal but the client reports that the browser did not start, set `AGY_AT_HOME_DISPLAY=:0` (or whatever `echo $DISPLAY` prints) in `~/.config/agy-at-home/config`.

### Headless server

A VM or server with no screen needs a virtual display for the browser and a temporary VNC connection for the one-time sign-in.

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

Add `AGY_AT_HOME_DISPLAY=:99` to `~/.config/agy-at-home/config`.

To view `:99` for sign-in, expose VNC on localhost only and forward it over SSH:

```bash
# on the server
x11vnc -display :99 -localhost -nopw -once &
# on your own computer
ssh -L 5900:127.0.0.1:5900 you@your-server
# then point a VNC viewer at localhost:5900
```

On a Tailscale network you can connect over your tailnet address instead of an SSH tunnel, if you trust everyone on that tailnet.

### Use a browser you already run

If a browser is already listening on the CDP port, the bridge reuses it, opens its tabs there, and closes each tab when the turn ends. Start it with a debugging port and a dedicated profile (Chrome 136 and later refuse a debugging port on the default profile):

```bash
google-chrome --remote-debugging-port=9226 --user-data-dir="$HOME/.config/agy-at-home/browser-profile"
```

If it uses a port other than `9226`, set `AGY_AT_HOME_CDP_PORT` in `~/.config/agy-at-home/config`.

### Sign in to Google

Do this once with the browser started **without** the debugging port. Google can reject sign-ins in a remote-controlled browser.

```bash
# use the same profile folder as AGY_AT_HOME_BROWSER_PROFILE
google-chrome --user-data-dir="$HOME/.config/agy-at-home/browser-profile" https://gemini.google.com
# headless server: prefix with DISPLAY=:99 and view it over VNC
```

1. Sign in to the Google account that has the **AGY at Home** connector.
2. Open a chat, type `@AGY` and confirm **AGY at Home** appears in the menu.
3. **Close the browser.** Only one browser process can use a profile at a time, and the bridge starts its own.

If the profile has more than one Google account, set `AGY_AT_HOME_ACCOUNT=you@gmail.com` in `~/.config/agy-at-home/config`. The bridge then stops with an error instead of running under the wrong account.

## 4. Install AGY at Home

Install `agent-browser` and run the top-level installer (skip `./install.sh` if you already ran `./install.sh --server ...` in step 2):

```bash
npm install -g agent-browser
cd ~/agy-at-home && ./install.sh
```

By default, `./install.sh` installs root-owned copies using `sudo`:

- Package: `/usr/local/lib/agy-at-home/agy_at_home/`
- Commands: `/usr/local/bin/agy-at-home` and `/usr/local/bin/agy-at-home-inbox`
- Agent config: `~/.config/agy-at-home/config` (folder mode `700`, created from [config.example](../config.example) if missing)

Root-owned is the default for security: your editor and shell run these files outside the server's sandbox, and the model runs without sudo so it cannot overwrite them. `PREFIX=~/.local ./install.sh` installs into `~/.local/lib/agy-at-home` and `~/.local/bin` without sudo, but in full mode the model can edit files under `~/.local`.

The model runs `agy-at-home-inbox` through the server's `run_command` to return answers, so `agy-at-home-inbox` must be on the `PATH` in `~/.config/agy-at-home/server.env`. `/usr/local/bin` is included by default. If you used a custom `PREFIX`, add `$PREFIX/bin` to `PATH=` in `~/.config/agy-at-home/server.env` and run `agy-at-home server restart`.

Run the doctor to verify every piece:

```bash
agy-at-home doctor
```

Fix any `FAIL` lines and run it again. Then run the live check, which sends a one-word test question through the full chain:

```bash
agy-at-home doctor --live
```

You can also test the CLI directly in a scratch folder:

```bash
mkdir -p /tmp/agy-test
agy-at-home ask -C /tmp/agy-test -m fast "Connectivity test: do not read or change any files, just answer OK."
```

## 5. Register it with your ACP client

`agy-at-home config` prints the exact configuration snippet with your installed binary path filled in. Clients invoke `agy-at-home` with `commandArgs: ["acp"]`.

**T3 Code.** Print the entry and add it under `providerInstances` in `~/.t3/userdata/settings.json` (back the file up first), then restart T3 Code:

```bash
agy-at-home config t3
```

T3 Code probes the agent and lists three models: `deep`, `fast` and `auto`.

**Zed.** Print the entry and add it under `agent_servers` in `~/.config/zed/settings.json`:

```bash
agy-at-home config zed
```

**Other ACP clients.** Run `/usr/local/bin/agy-at-home acp` over stdio (running `agy-at-home` with no arguments and a non-tty stdin also starts ACP mode).

ACP clients often launch agents with a shorter `PATH` and fewer environment variables than your terminal. If `agy-at-home doctor` passes in your terminal but the client fails, set `AGY_AT_HOME_PATH` and `AGY_AT_HOME_DISPLAY` in `~/.config/agy-at-home/config`.

## 6. Test it end to end

In a scratch git folder, **not** inside `~/agy-at-home/server` (the server hides its own folder from the model):

1. Open a thread with **AGY at Home** using model `fast` and ask it to read one file and run one command, for example: "Read README.md and run `ls -la`, then summarize."
2. Confirm you see progress lines, a tool row for the read, a tool row for the command, and the final answer with a chat link at the end.
3. Send a follow-up that refers to the first answer. Confirm it remembers the earlier turn.
4. Confirm no leftover chat tabs remain open in the browser.

## Troubleshooting

Logs to check:

- Agent and ACP calls: `~/.cache/agy-at-home/agent.log`
- MCP server: `agy-at-home server logs` (or `journalctl --user -u agy-at-home-server -n 100`)
- Browser startup: `~/.cache/agy-at-home/browser.log`

| Symptom | Likely cause | Fix |
|---|---|---|
| AGY at Home does not show up in the client | Wrong `commandPath` or `commandArgs`, or client was not restarted | Run `agy-at-home config t3` (or `zed`), check `commandArgs` is `["acp"]`, restart client, check `agent.log` for `initialize` |
| Browser fails to start (exit 1) | No display, wrong browser binary, or profile is open in another browser | Close other browsers using that profile; set `AGY_AT_HOME_DISPLAY` or `AGY_AT_HOME_BROWSER`; read `~/.cache/agy-at-home/browser.log` |
| Account mismatch error | Signed-in account does not match `AGY_AT_HOME_ACCOUNT` | Sign in to the right account ([Sign in to Google](#sign-in-to-google)) or update `AGY_AT_HOME_ACCOUNT` |
| Web app shows a sign-in page | Profile was never signed in, or Google session expired | Follow [Sign in to Google](#sign-in-to-google) again |
| Exit 3 (no tools) | Connector not attached, server unreachable, or tool-call quota reached | Check `@AGY` appears in a chat and matches `AGY_AT_HOME_CONNECTOR`; run `agy-at-home doctor`; otherwise wait for quota reset |
| Turn hangs until timeout | Connector waiting for an "Allow" click, or `agy-at-home-inbox` not on server `PATH` | Set connector tools to Always allow; check `agy-at-home doctor` for `agy-at-home-inbox` on server `PATH` |
| No tool rows, but answers work | Wrong server unit, env file or activity log path | Run `agy-at-home doctor`; set `AGY_AT_HOME_SERVER_UNIT`, `AGY_AT_HOME_SERVER_ENV` or `AGY_AT_HOME_ACTIVITY` |
| Works in terminal, fails in ACP client | Client has a shorter `PATH` or no `DISPLAY` | Set `AGY_AT_HOME_PATH` and `AGY_AT_HOME_DISPLAY` in `~/.config/agy-at-home/config` |
| Model or Task-mode selection fails | Google changed UI labels in the Gemini web app | Update the UI labels in `agy_at_home/bridge.py` and re-run `./install.sh` |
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

Remove the `agy-at-home` entry from your ACP client's settings, remove the **AGY at Home** connector in the Gemini web app's settings, and delete `~/.local/state/agy-at-home/oauth.json` (already removed above) so old tokens stop working.

## Let your coding agent do it

Paste this into Claude Code, Codex or another coding agent that can run shell commands on the machine:

```text
Set up AGY at Home on this machine so I can use the Gemini web app as a coding agent from the
terminal and my ACP client. Follow the guide at
https://github.com/Wizhill05/agy-at-home/blob/main/docs/setup.md step by step.

- Stop and ask me whenever a step is marked (you), or needs something only I can give: choosing
  the public URL and domain, adding the connector in the Gemini web app, signing in to Google
  in the browser, and anything that needs sudo.
- Install AGY at Home early (step 4) so you can run `agy-at-home doctor` after each step, and
  keep going until it shows no FAIL lines. Then run `agy-at-home doctor --live`.
- Back up every settings file before you change it.
- Finish with the end-to-end test in step 6, then report what you installed, every file you
  changed (with its backup), and the doctor and test results.
```
