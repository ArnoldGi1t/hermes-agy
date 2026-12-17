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
| **Agent + CLI** | Provides `agy-at-home setup`, `ask`, `acp`, `doctor`, `config`, `server` and `uninstall` | `agy_at_home/`, `bin/` |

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

Clone the repo and run `./install.sh` as your normal user (**never** with `sudo` — `./install.sh` and `agy-at-home setup` ask for your sudo password themselves whenever a step needs root):

```bash
git clone https://github.com/Wizhill05/agy-at-home.git ~/agy-at-home
cd ~/agy-at-home
./install.sh
```

`./install.sh` installs the package and CLI root-owned into `/usr/local` (or into `~/.local` with `PREFIX=~/.local ./install.sh`), records `AGY_AT_HOME_SERVER_DIR`, and prompts `Run setup now? [Y/n]`.

Press Enter to accept each default. On a fresh run, **`agy-at-home setup`** prints a short overview (about 5 minutes; only three things require a browser: Tailscale login/Funnel approval, Google sign-in, and adding the connector in Gemini) and walks through 7 steps:

1. **Requirements** (`requirements`) — checks Python 3.10+, Node.js 18+, `agent-browser`, `uv`, `bubblewrap`, systemd user session, a Chromium-based browser (and `Xvfb` on headless machines). If anything is missing, prints the exact commands and asks once: `Install what's missing now? [Y/n]`, runs them (using `sudo` only where needed), and re-checks automatically.
2. **Access & public URL** (`access_url`) — picks a free local port (starting at `8791`, moving to `8792+` if another program holds it), then offers the recommended default:
   ```text
   Recommended: full access (the model can read/edit files and run commands as you, never sudo)
                + Tailscale Funnel (free, permanent HTTPS address)
   Press Enter to use this, or type c to choose: 
   ```
   Typing `c` lets you pick sandboxed mode or another tunnel (Cloudflare named tunnel, ngrok static domain, custom reverse proxy, or a temporary Cloudflare quick tunnel). For Tailscale, setup asks once before running any root steps (`install Tailscale`, `start tailscaled`, `let <user> manage Tailscale without sudo`), runs `tailscale up` (streaming any login URL), and enables Funnel on an unused HTTPS port (`443`, `8443`, or `10000`) without touching other services.
3. **MCP server** (`server`) — re-checks the port (updating the tunnel automatically if it changed), runs `server/install.sh` (resetting any failed state first), verifies local and public `/health`, and offers `loginctl enable-linger` via `sudo`.
4. **Google sign-in** (`sign_in`) — opens `https://gemini.google.com` in the bridge browser. On headless machines, setup starts a virtual display (`agy-at-home-display.service`, Xvfb on `:99`), saves `AGY_AT_HOME_DISPLAY=:99` in `~/.config/agy-at-home/config`, and prints `x11vnc` + SSH tunnel instructions so you can view it. If already signed in, asks `Signed in as you@gmail.com. Use this account? [Y/n]`; otherwise waits for you to sign in, detects the account, probes it, and saves `AGY_AT_HOME_ACCOUNT`.
5. **Plan check** (`plan`) — reuses the account probe to check available modes and Task mode, and saves `AGY_AT_HOME_MODEL` (`deep` or `auto`).
6. **Connect Gemini (your part)** (`connector`) — opens `<url_prefix>/customize/connectors` in the bridge browser, copies `<public-url>/mcp` to the clipboard, and prints the six screens and your passphrase:
   1. Click **+** (Create custom app) at the top right
   2. **MCP Server URL:** `https://<your-host>/mcp` (copied to the clipboard), then **Next**
   3. Tick **"I understand and accept…"**, then **Connect**
   4. Google: **"Link your Google Account and …"** — click **Agree and continue**
   5. **"Authorize AGY at Home"** page from this machine: enter the **Passphrase**, then **Authorize**
   6. **"Save your custom app"**: App name **AGY at Home**, then **Connect**

   Setup watches your server's OAuth store until Gemini authorizes, waits for you to finish step 6 and press Enter, verifies `"AGY at Home"` appears in Gemini, and shows the optional **Allow** permissions step (Custom apps → AGY at Home → Available actions → set **Read only** and **Write / delete** to **Allow**).
7. **Live test** (`live_test`) — runs `agy-at-home doctor --live`, prints how to use `agy-at-home ask`, and prints the matching `agy-at-home config t3` or `zed` snippet if either editor is detected.

### Resuming and flags

Press **Ctrl+C** at any point — progress is saved after every step in `~/.config/agy-at-home/setup.json` (mode `600`). Re-running `agy-at-home setup` checks completed steps and picks up right where you left off.

```bash
agy-at-home setup                # start or resume guided setup
agy-at-home setup --status       # show which steps are done vs pending
agy-at-home setup --from server  # redo from a specific step (name or number 1-7)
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
| Port already in use (another program answers `/health` or server fails to bind) | Another local service already listens on `8791` | Run `agy-at-home setup --from server` (picks a free port automatically and updates the tunnel), or pass `PORT=8792 ./server/install.sh …` |
| `"start of the service was attempted too often"` (`start-limit-hit`) | systemd stopped restarting the unit after repeated failures | Run `systemctl --user reset-failed agy-at-home-server` then `agy-at-home server restart` |
| Tailscale `"Access denied: serve config denied"` | Your user is not set as Tailscale operator | Run `sudo tailscale set --operator=$USER`, then retry |
| Ran `install.sh` or `setup` with `sudo` | Files and systemd checks ran as `root` instead of your user | Re-run without `sudo` as your normal user, and remove `/root/.config/agy-at-home` (`sudo rm -rf /root/.config/agy-at-home`) |
| Tailscale Funnel waits for admin approval | Funnel is not enabled on your tailnet yet | Open the approval link printed by Tailscale as a tailnet admin; if you cannot, press Ctrl+C, run `agy-at-home setup --from access_url`, type `c`, and pick another tunnel |
| MCP Server URL not copied to clipboard on Wayland | `wl-copy` is not installed | Install `wl-clipboard` (or copy the URL directly from the terminal output) |

## Updating

```bash
cd ~/agy-at-home
git pull
./install.sh
agy-at-home server restart
```

If server dependencies changed in `server/pyproject.toml`, run `(cd server && uv sync)` before restarting the server.

## Uninstall

Run the built-in uninstaller as your normal user (never with `sudo`):

```bash
agy-at-home uninstall                  # shows the removal plan and asks before deleting
agy-at-home uninstall --keep-config    # keeps ~/.config/agy-at-home (config, server.env, browser profile)
agy-at-home uninstall --yes            # skips the confirmation prompt
```

`agy-at-home uninstall` stops and removes `agy-at-home-server.service`, `agy-at-home-tunnel.service`, and `agy-at-home-display.service` (if installed on a headless machine), turns off AGY at Home's Tailscale Funnel mapping (without touching other Funnel/Serve entries), removes `~/.cloudflared/agy-at-home.yml` if setup wrote it, removes cache/state/config folders, and removes the installed binaries (asking for `sudo` only for `/usr/local`). It never deletes your cloned repo or custom browser profiles outside `~/.config/agy-at-home`, and prints the remaining manual steps (removing **AGY at Home** in Gemini, removing your ACP client entry, deleting the repo folder, and disabling linger if nothing else needs it).

Manual fallback (if `agy-at-home` is no longer on `PATH`):

```bash
systemctl --user disable --now agy-at-home-server.service agy-at-home-tunnel.service agy-at-home-display.service
systemctl --user reset-failed agy-at-home-server.service agy-at-home-tunnel.service agy-at-home-display.service
rm -f ~/.config/systemd/user/agy-at-home-server.service ~/.config/systemd/user/agy-at-home-tunnel.service ~/.config/systemd/user/agy-at-home-display.service
systemctl --user daemon-reload
tailscale funnel --https=443 off                 # use the port AGY at Home used; never `tailscale funnel reset`
sudo rm -rf /usr/local/lib/agy-at-home /usr/local/bin/agy-at-home /usr/local/bin/agy-at-home-inbox
# if installed with PREFIX=~/.local instead:
# rm -rf ~/.local/lib/agy-at-home ~/.local/bin/agy-at-home ~/.local/bin/agy-at-home-inbox
rm -rf ~/.config/agy-at-home ~/.cache/agy-at-home ~/.local/state/agy-at-home
```

Then remove the `agy-at-home` entry from your ACP client's settings and remove the **AGY at Home** connector in the Gemini web app's settings.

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

`agy-at-home setup` handles the virtual display automatically on headless machines: it installs `xvfb`, starts `agy-at-home-display.service` running `Xvfb` on `:99`, and saves `AGY_AT_HOME_DISPLAY=:99` in `~/.config/agy-at-home/config`. You only need `x11vnc` and an SSH tunnel to view `:99` while signing in to Google and adding the connector:

```bash
# on the server
x11vnc -display :99 -localhost -nopw -once &
# on your own computer
ssh -L 5900:127.0.0.1:5900 you@your-server
# then point a VNC viewer at localhost:5900
```

If you are setting up the virtual display by hand instead of using `agy-at-home setup`:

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

Then add `AGY_AT_HOME_DISPLAY=:99` to `~/.config/agy-at-home/config`.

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
