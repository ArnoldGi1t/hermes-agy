# Setting up neon-acp

This guide goes from a fresh Linux machine to a working **Gemini Neon** agent in your ACP client. It takes 30 to 60 minutes, most of it spent on the public URL and the browser sign-in.

You'll set up four pieces. Each one depends on the ones before it:

```
 your ACP client ──▶ neon-acp ──▶ ask-gemini ──▶ a Chrome it controls ──▶ gemini.google.com
 (T3 Code, Zed)      (this repo)   (fatypc bridge)  (signed in to Google)         │
                                                                                 │ Gemini calls tools through
                                                                                 ▼ the "Fatypc" connector
                                         your files and shell ◀── fatypc server ◀── public https URL
```

| Piece | What it is | Where it comes from |
|---|---|---|
| **fatypc server** | MCP server that gives Gemini file and shell tools on this machine | [Wizhill05/fatypc](https://github.com/Wizhill05/fatypc) |
| **Gemini connector** | The fatypc server added to your Gemini account as a custom connector | You, in the Gemini web app |
| **Bridge** | `ask-gemini` and `gemini-inbox` (in fatypc's `bridge/`), plus [agent-browser](https://www.npmjs.com/package/agent-browser) and a Chromium-based browser | fatypc repo, npm |
| **neon-acp** | Turns your client's ACP calls into `ask-gemini` runs and streams the results back | This repo |

At any point, `neon-acp doctor` (step 6) checks all of it and tells you what's missing. You can install neon-acp first just to get the doctor, then work through its list.

Steps marked **(you)** need a person: a Google sign-in, a click in the Gemini web app, or a choice about your domain. A coding agent can do every other step. See [Let your coding agent do it](#let-your-coding-agent-do-it).

## Before you start

You need:

- **A Linux machine with systemd.** A VM or a spare machine is best: in full mode, Gemini can do anything your user account can (read fatypc's [Security](https://github.com/Wizhill05/fatypc#security) section). macOS and Windows aren't supported, since fatypc needs systemd and bubblewrap. WSL2 with systemd turned on might work, but nobody has tested it.
- **A Google account where the Gemini web app has the Neon ("Deeper analysis") model and custom connectors.** Check both at [gemini.google.com](https://gemini.google.com): the model picker should list "Deeper analysis", and Settings should have a Connectors page.
- **A way to give the machine a stable public https URL.** Gemini connects to fatypc from Google's servers, so `localhost` won't do. Options are under [Public URL](#public-url).
- **A Chromium-based browser** (Chrome, Chromium, Brave, Edge). Firefox and Safari don't work. See [3. The browser](#3-the-browser).
- **An ACP client** that can run a local agent command: [T3 Code](https://github.com/pingdotgg/t3code) (tested) or [Zed](https://zed.dev/docs/ai/external-agents).

## 1. Packages

Debian or Ubuntu:

```bash
sudo apt install git bubblewrap python3 nodejs npm
curl -LsSf https://astral.sh/uv/install.sh | sh     # uv, for the fatypc server
python3 --version                                   # needs 3.10 or newer
node --version                                      # needs 18 or newer
```

On other distributions, install the same things with your package manager. A Chromium-based browser comes in step 3.

## 2. The fatypc server

### Public URL

Pick how the internet reaches `127.0.0.1:8791` on this machine. The URL must stay the same across restarts, because Gemini remembers it.

| Option | Needs | URL looks like |
|---|---|---|
| **Cloudflare named tunnel** (tested) | A domain on Cloudflare (free plan is fine) | `https://mcp.yourdomain.com` |
| **Tailscale Funnel** | A Tailscale account | `https://<machine>.<tailnet>.ts.net` |
| **ngrok** with a static domain | An ngrok account | `https://<name>.ngrok-free.app` |
| Reverse proxy on a server you own | A server and a domain | your choice |

The Cloudflare commands are in fatypc's README under [Getting a public URL](https://github.com/Wizhill05/fatypc#getting-a-public-url). For Tailscale Funnel, `tailscale funnel --bg 8791` is the whole setup. A `trycloudflare.com` quick tunnel works for a first try, but its URL changes on every restart, and you'd have to re-add the connector each time.

### Install

```bash
git clone https://github.com/Wizhill05/fatypc.git ~/fatypc
cd ~/fatypc
./install.sh https://mcp.yourdomain.com
# with a Cloudflare tunnel config, so the tunnel runs as a service too:
# ./install.sh https://mcp.yourdomain.com full --tunnel ~/.cloudflared/fatypc.yml
./run.sh status        # service active, and /health answers
```

`install.sh` prints the passphrase. You'll need it in the next step (`./run.sh passphrase` shows it again). Run `sudo loginctl enable-linger $USER` once if the server should start at boot without you logged in.

Use full mode (the default) with neon-acp. Sandboxed mode (`./install.sh <url> ~/projects`) limits Gemini to one folder, so Neon threads only work in folders under it.

### Add the connector to Gemini (you)

1. Open [gemini.google.com](https://gemini.google.com) as the Google account you'll use, then Settings → Connectors (also at `gemini.google.com/u/<n>/customize/connectors`). Add a custom connector with the URL `https://mcp.yourdomain.com/mcp`.
2. A login page served by your fatypc opens. Enter the passphrase.
3. Name the connector **Fatypc**. Another name works too, but then set `GEMINI_APP_NAME` to it in step 6.
4. Set its tools to **Always allow**. Otherwise Gemini stops at the first tool call and waits for a click nobody makes.

The labels in Gemini's settings change from time to time. Look for "Connectors", "Apps" or "Custom MCP".

## 3. The browser

`ask-gemini` drives Gemini in a real browser over the Chrome DevTools Protocol (CDP). By default it starts its own browser with a separate profile (`~/.config/fatypc/chrome-profile`) and debugging port 9226, so it doesn't touch your everyday browser. That browser profile has to be signed in to Google once.

| Browser | Works? | Setting |
|---|---|---|
| Google Chrome | Yes, tested | Nothing; found automatically |
| Chromium from your distro's package | Yes | Nothing; found automatically |
| Chromium as a Snap (Ubuntu's default) | Yes, with one change | A Snap can't use a hidden profile folder: set `GEMINI_CHROME_PROFILE=~/gemini-chrome`, or install Chrome's `.deb` |
| Brave, Edge, Vivaldi, Opera | Should work (Chromium-based), untested | `GEMINI_CHROME=/usr/bin/brave-browser` (or that browser's command) |
| Flatpak browsers | Untested; the sandbox may block the debugging port or the profile folder | Prefer a native package |
| Firefox, Safari | No | They don't support the protocol agent-browser uses |

Settings go in `~/.config/neon-acp/config` (created in step 6), and neon-acp passes them on to `ask-gemini`. [config.example](../config.example) lists them all.

Install Chrome on Debian or Ubuntu if you have no browser yet:

```bash
wget https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb
sudo apt install ./google-chrome-stable_current_amd64.deb
```

Then follow whichever case fits the machine.

### Desktop Linux

You're logged in to a graphical desktop, so the browser has a screen. Go straight to [Sign in to Google](#sign-in-to-google).

One catch: ACP clients started from a desktop launcher sometimes don't get `DISPLAY`. If doctor passes in your terminal but the client reports "Chrome didn't come up", add `GEMINI_DISPLAY=:0` (or whatever `echo $DISPLAY` prints) to the config.

### Headless server

A VM or server with no screen needs a virtual display for the browser, plus a way to see it once for the sign-in.

```bash
sudo apt install xvfb x11vnc
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/gemini-display.service <<'EOF'
[Unit]
Description=Virtual display :99 for the Gemini browser

[Service]
ExecStart=/usr/bin/Xvfb :99 -screen 0 1400x1000x24 -nolisten tcp
Restart=always

[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
systemctl --user enable --now gemini-display
```

Then set `GEMINI_DISPLAY=:99` in `~/.config/neon-acp/config`.

To see the display for the sign-in, serve it over VNC, but only to localhost, and reach it through SSH:

```bash
# on the server
x11vnc -display :99 -localhost -nopw -once &
# on your own computer
ssh -L 5900:127.0.0.1:5900 you@your-server
# then point a VNC viewer at localhost:5900
```

On a Tailscale network you can skip the SSH tunnel and connect to the server's Tailscale address, as long as you trust everyone on that tailnet.

### Use a browser you already run

If a browser already listens on the debugging port, `ask-gemini` uses it and opens its tabs there, and neon-acp closes each tab when the turn ends. That's useful when you already keep a browser running as a service. Start it with a debugging port and a dedicated profile (Chrome 136 and later refuse a debugging port on the default profile):

```bash
google-chrome --remote-debugging-port=9226 --user-data-dir=$HOME/gemini-chrome
```

If it uses a port other than 9226, set `GEMINI_CDP_PORT` to that port.

### Sign in to Google

Do this once, with the browser started **without** the debugging port. Google can refuse sign-ins in a browser that is being remote-controlled.

```bash
# use the same profile folder ask-gemini will use (GEMINI_CHROME_PROFILE, if you changed it)
google-chrome --user-data-dir=$HOME/.config/fatypc/chrome-profile https://gemini.google.com
# headless server: prefix with DISPLAY=:99 and watch it over VNC
```

1. Sign in to the Google account that has the connector.
2. Open a chat, type `@Fatypc` and check that the connector shows up in the menu.
3. **Close the browser.** Only one browser can use a profile at a time, and `ask-gemini` starts its own.

If the profile has more than one Google account, set `GEMINI_ACCOUNT=you@gmail.com`. `ask-gemini` then stops with an error instead of running as the wrong account.

## 4. The bridge

```bash
npm install -g agent-browser
cd ~/fatypc/bridge && ./install.sh      # root-owned copies in /usr/local/bin (asks for sudo)
```

The sudo install is deliberate. Gemini runs without sudo, so it can't change the commands that you and your agent run. `PREFIX=~/.local/bin ./install.sh` avoids sudo, but then Gemini can edit those files in full mode.

Gemini runs `gemini-inbox` through fatypc's `run_command` to hand back its answer, so `gemini-inbox` must be on the `PATH` in fatypc's settings (`~/.config/fatypc/env`). `/usr/local/bin` usually is. If you used another `PREFIX`, add that folder to the `PATH=` line there and run `systemctl --user restart fatypc`.

Try the bridge on its own. It opens Gemini, asks one question and prints the answer:

```bash
mkdir -p /tmp/neon-test
echo "Connectivity test: don't read or change any files, just hand in the single word OK." \
  | ask-gemini -C /tmp/neon-test --model hydrogen --new --window 0 --timeout 600
```

If this works, the hard part is done.

## 5. Tool rows (recommended)

Without this step neon-acp still works, but threads show only progress and the answer, without a row for each file read, command and edit. fatypc needs a small patch so that it logs every tool call:

```bash
cd ~/fatypc
git apply ~/neon-acp/fatypc-activity-log.patch     # path to your neon-acp clone
systemctl --user restart fatypc
```

The log goes to `state/activity.jsonl` in the fatypc folder, which Gemini can't see. neon-acp finds it through the `fatypc` systemd unit. If you run fatypc another way, set `NEON_ACP_FATYPC_DIR` or `NEON_ACP_ACTIVITY` in the config.

## 6. neon-acp

```bash
git clone https://github.com/Wizhill05/neon-acp.git ~/neon-acp
cd ~/neon-acp && ./install.sh
```

This installs `~/.local/bin/neon-acp` (`PREFIX=/usr/local/bin ./install.sh` for elsewhere), creates `~/.config/neon-acp/config` from [config.example](../config.example), and runs the doctor:

```
$ neon-acp doctor
fatypc server (Gemini's hands on this machine)
  [  ok  ] fatypc.service is running from /home/you/fatypc
  [  ok  ] answers on http://127.0.0.1:8791/health
  [  ok  ] public URL https://mcp.yourdomain.com reaches it
  [ warn ] fatypc doesn't write an activity log, so threads show no tool rows
           fix: cd /home/you/fatypc && git apply .../fatypc-activity-log.patch && ...
Bridge (drives the Gemini web app)
  [  ok  ] ask-gemini /usr/local/bin/ask-gemini
  [ FAIL ] agent-browser not found on PATH
           fix: npm install -g agent-browser   (needs Node.js 18+)
...
```

Fix the `FAIL` lines, run it again, then run the live check, which sends Gemini a one-word question through the whole chain:

```bash
neon-acp doctor --live
```

## 7. Register it with your ACP client

`neon-acp config` prints the snippet for each client with your install path filled in.

**T3 Code.** Add the entry under `providerInstances` in `~/.t3/userdata/settings.json` (back the file up first), then restart T3 Code:

```bash
neon-acp config t3
```

T3 Code probes the agent and lists three models: `neon`, `hydrogen` and `auto`.

**Zed.** Add the entry under `agent_servers` in `~/.config/zed/settings.json`:

```bash
neon-acp config zed
```

**Other ACP clients.** Run the `neon-acp` command with no arguments over stdio.

ACP clients often start agents with a shorter `PATH` and fewer environment variables than your terminal. If something passes in `neon-acp doctor` but fails in the client, put the missing folders in `NEON_ACP_PATH` and the missing settings (`GEMINI_DISPLAY`, for example) in the config file.

## 8. Test it end to end

In a scratch git folder, **not** inside the fatypc folder (Gemini can't see that one):

1. Open a thread on Gemini Neon with model `hydrogen` (it's faster) and ask it to read one file and run one command, for example "Read README.md and run `ls -la`, then summarise".
2. You should see progress lines, a tool row for the read and one for the command, then the answer with a Gemini chat link at the end.
3. Send a follow-up that refers to the first answer. The reply should know what it said before.
4. Afterwards, no Gemini tabs should be left open in the browser.

## Troubleshooting

Logs: `~/.cache/neon-acp/proxy.log` (every call the client made), `journalctl --user -u fatypc -n 100` (the server), and `fatypc-chrome.log` in `/tmp` (browser start-up).

| Symptom | Likely cause | Fix |
|---|---|---|
| Gemini Neon doesn't show up in the client | Wrong `commandPath`, or the client wasn't restarted | `neon-acp config t3` for the right path, restart the client, check `proxy.log` for an `initialize` line |
| `ask-gemini failed (exit 1)` … `Chrome didn't come up` | No display, wrong browser command, or the profile is open in another browser | Close other browsers using that profile; set `GEMINI_DISPLAY` / `GEMINI_CHROME`; read `/tmp/fatypc-chrome.log` |
| `Gemini opened as X, not Y` | The profile's signed-in account isn't `GEMINI_ACCOUNT` | Sign in to the right account ([Sign in to Google](#sign-in-to-google)) or change `GEMINI_ACCOUNT` |
| Gemini shows a sign-in page | The profile was never signed in, or the session expired | [Sign in to Google](#sign-in-to-google) again |
| `exit 3: Gemini had no tools` | Connector not attached, fatypc unreachable, or Gemini's tool-call quota used up | Check `@Fatypc` appears in a chat and matches `GEMINI_APP_NAME`; `neon-acp doctor` for the server and public URL; otherwise wait for the quota to reset |
| A turn hangs until it times out | Gemini is waiting for an "Allow" click, or can't run `gemini-inbox` | Set the connector's tools to Always allow; doctor checks `gemini-inbox` is on fatypc's `PATH` |
| No tool rows, but answers work | Activity-log patch missing, or neon-acp is reading the wrong log | `neon-acp doctor`; set `NEON_ACP_FATYPC_UNIT`, `NEON_ACP_FATYPC_DIR` or `NEON_ACP_ACTIVITY` |
| Works in the terminal, fails in the client | The client's `PATH` or `DISPLAY` differs | `NEON_ACP_PATH`, `GEMINI_DISPLAY` in the config file |
| Model or Task-mode selection fails | Gemini changed its UI labels | Update `MODELS` / `start_chat` in fatypc's `bridge/ask_gemini.py` and reinstall the bridge |
| Passphrase rejected on the connector login | Typo, or the rate limit kicked in | `./run.sh passphrase` shows it; wait 15 minutes after repeated failures |

## Updating

```bash
cd ~/fatypc && git stash && git pull && git stash pop     # keeps the activity-log patch
(cd bridge && ./install.sh) && systemctl --user restart fatypc
cd ~/neon-acp && git pull && ./install.sh
```

If `git stash pop` conflicts, drop the stash with `git checkout server.py && git stash drop`, then apply the patch again (step 5).

## Uninstall

```bash
rm ~/.local/bin/neon-acp; rm -r ~/.config/neon-acp ~/.cache/neon-acp
# remove the gemini-neon entry from your client's settings
cd ~/fatypc && ./run.sh stop                # stops and disables the server (and tunnel)
sudo rm /usr/local/bin/ask-gemini /usr/local/bin/gemini-inbox
```

Then remove the connector in Gemini's settings and delete `~/fatypc/state/oauth.json` so old tokens stop working.

## Let your coding agent do it

Paste this into Claude Code, Codex or another coding agent that can run shell commands on the machine:

```text
Set up neon-acp on this machine so I can use the Gemini web app (Neon model) as an agent in my
ACP client. Follow the guide at https://github.com/Wizhill05/neon-acp/blob/main/docs/setup.md
step by step.

- Stop and ask me whenever a step is marked (you), or needs something only I can give: choosing
  the public URL and domain, adding the connector in the Gemini web app, signing in to Google
  in the browser, and anything that needs sudo.
- Install neon-acp early (step 6) so you can run `neon-acp doctor` after each step, and keep
  going until it shows no FAIL lines. Then run `neon-acp doctor --live`.
- Back up every settings file before you change it.
- Finish with the end-to-end test in step 8, then report what you installed, every file you
  changed (with its backup), and the doctor and test results.
```
