# CLI reference (`agy-at-home`)

Complete reference for every `agy-at-home` command, option, example, and exit code.

Run `agy-at-home --help` for the grouped overview, or `agy-at-home help <command>` / `agy-at-home <command> --help` for detailed help in the terminal.

## Command overview

| Group | Command | What it does |
|---|---|---|
| **Get started** | [`setup`](#setup) | Guided, resumable 7-step setup |
| | [`status`](#status) | Fast one-screen status overview (`--json` for agents) |
| | [`doctor`](#doctor) | Full diagnostic check (`--live` for an end-to-end test) |
| **Use** | [`ask`](#ask) | Ask Gemini a question about a folder |
| | [`acp`](#acp) | Run the ACP agent over stdio |
| | [`bridge`](#bridge) | Run the low-level browser bridge directly |
| **Change settings** | [`config`](#config) | Client snippets (`t3`/`zed`/`all`) and `AGY_AT_HOME_*` settings |
| | [`browser`](#browser) | Inspect, choose, open, restart, or stop the bridge browser |
| | [`account`](#account) | Show, verify/set, or reset the Google account |
| | [`model`](#model) | Show or set the default Gemini model |
| | [`connector`](#connector) | Show MCP URL and setup steps, or rename the connector |
| **Server & tunnel** | [`server`](#server) | Control the MCP server systemd user service |
| | [`tunnel`](#tunnel) | Inspect or bring up the public HTTPS tunnel |
| | [`logs`](#logs) | View server, browser, or setup tunnel logs |
| **Maintenance** | [`update`](#update) | Update to the latest release (or `--check`) |
| | [`completion`](#completion) | Print bash, zsh, or fish completion script |
| | [`version`](#version) | Print installed version (or `--check`) |
| | [`uninstall`](#uninstall) | Remove AGY at Home from this machine |
| | [`help`](#help) | Show overview or per-command help |

---

## Get started

### `setup`

```bash
agy-at-home setup [options]
```

Guided, resumable setup from a fresh install to a working Gemini connector. Interrupt with Ctrl-C at any time and re-run to resume. Never run with `sudo`. See [docs/setup.md](setup.md) for the full walkthrough.

**Options:**

- `--agent`: non-interactive mode for coding agents (also `AGY_AT_HOME_AGENT=1`).
- `--status`: show which of the 7 setup steps are done vs pending.
- `--json`: with `--status`, output machine-readable JSON.
- `--from STEP`: resume from a step name or number 1–7 (`requirements`, `access_url`, `server`, `sign_in`, `plan`, `connector`, `live_test`).
- `--restart`: clear saved setup progress and start over.
- `-y`, `--yes`: accept defaults without prompting.
- `--tunnel tailscale|cloudflare`: choose tunnel type.
- `--account EMAIL`: Google account email to use.
- `--port N`: local MCP server port (default `8791`).

**Examples:**

```bash
agy-at-home setup
agy-at-home setup --status
agy-at-home setup --from server
agy-at-home setup --agent
```

**Exit codes:** `0` complete/status ok, `2` bad flags or non-TTY interactive run, `10` (`--agent`) needs sudo command run by user, `11` (`--agent`) needs human browser action, `12` (`--agent`) setup error.

---

### `status`

```bash
agy-at-home status [--json]
```

Prints a fast, one-screen overview of AGY at Home: version, setup progress (`x/7` steps done and next step), MCP server unit state and local `/health`, public URL and tunnel state (Tailscale `BackendState` + Funnel status or `cloudflared` unit), browser binary/attached CDP port and running status, Google account, model, and connector name. Never makes a live Gemini call and never prompts for `sudo`.

**Options:**

- `--json`: output structured JSON (useful for scripts and coding agents).

**Examples:**

```bash
agy-at-home status
agy-at-home status --json
```

**Exit codes:** `0` success, `2` usage error.

---

### `doctor`

```bash
agy-at-home doctor [--live]
```

Checks every component of the setup (config, cache, MCP server unit, local and public `/health`, Tailscale status, `agy-at-home-inbox`, bridge, `agent-browser`, Chromium browser/profile, and ACP client configuration).

**Options:**

- `--live`: sends a one-word test question through the Gemini web app end to end.

**Examples:**

```bash
agy-at-home doctor
agy-at-home doctor --live
```

**Exit codes:** `0` no blocking failures (may have warnings), `1` one or more failures, `2` usage error.

---

## Use

### `ask`

```bash
agy-at-home ask [options] [QUESTION...]
```

Asks Gemini a question about a folder on this machine. The final answer goes to stdout; progress and tool lines go to stderr. Piped stdin is appended to the question (or used as the question when no positional text is passed).

**Options:**

- `-C DIR`: project folder (default: current directory).
- `-m`, `--model best|deep|fast|auto|code`: model to use (default: `AGY_AT_HOME_MODEL` or `best`: Neon on a paid plan, Auto otherwise).
- `-c`, `--continue`: continue the last `ask` session for this folder.
- `--chat`: turn off Task mode (Task mode is on by default).
- `--window MIN`: keep one chat open for `MIN` minutes (default: `0`).
- `--timeout SEC`: seconds to wait for an answer (default: `3600`).
- `--account EMAIL`: require a specific Google account in the browser.
- `-q`, `--quiet`: hide progress and tool lines on stderr.

**Examples:**

```bash
agy-at-home ask "why does the build fail?"
git diff | agy-at-home ask "review this diff for bugs"
agy-at-home ask -C ~/src/my-app -m fast "where are retries configured?"
agy-at-home ask -c "write a test for that case"
```

**Exit codes:**

| Code | Meaning |
|---|---|
| `0` | Answered |
| `1` | Timeout, browser error, or account mismatch |
| `2` | Usage error |
| `3` | Model had no tools after a retry |
| `5` | Model not available on this Google account's plan |
| `6` | Connector missing from Gemini's `@` menu |
| `7` | Usage limit reached |
| `8` | MCP server or tunnel is down |
| `130` | Interrupted with Ctrl-C |

---

### `acp`

```bash
agy-at-home acp
```

Runs the Agent Client Protocol (ACP) server over stdin/stdout for editors like T3 Code and Zed. Also runs automatically when `agy-at-home` is invoked with no arguments and non-tty stdin.

---

### `bridge`

```bash
agy-at-home bridge [options] [QUESTION]
agy-at-home bridge --probe [--account EMAIL]
```

Runs the low-level browser bridge (`agy_at_home/bridge.py`) directly.

**Options:** `-C DIR`, `--model best|deep|fast|code|auto`, `--task`, `--new`, `--window MIN`, `--timeout SEC`, `--account EMAIL`, `--probe`, `--print-prompt`, `--inbox-only`.

**Examples:**

```bash
agy-at-home bridge --probe
agy-at-home bridge -C . --model fast --task --window 0 "summarize this repo"
```

**Exit codes:** `0` answered/probed, `1` timeout/browser/account error, `2` usage error, `3` no tools, `4` `--inbox-only` found no open session, `5` plan/mode unavailable, `6` connector missing, `7` usage limit, `8` MCP server/tunnel down.

---

## Change settings

### `config`

```bash
agy-at-home config [t3|zed|all]
agy-at-home config list
agy-at-home config get KEY
agy-at-home config set KEY VALUE
agy-at-home config unset KEY
agy-at-home config path
agy-at-home config edit
```

Prints ACP client configuration snippets (`t3`, `zed`, or `all`), or reads and updates `AGY_AT_HOME_*` settings in `~/.config/agy-at-home/config`.

- `config list`: displays effective values for all documented `AGY_AT_HOME_*` keys (plus any custom `AGY_AT_HOME_*` keys in the file), marking whether each value comes from `(config)`, `(env)`, or `(default)`.
- `config get KEY`: prints the value of `KEY` from the config file (exits `1` if unset).
- `config set KEY VALUE`: saves `KEY=VALUE` atomically (mode `600`).
- `config unset KEY`: removes `KEY` from the config file.
- `config path`: prints the path to the config file.
- `config edit`: opens the config file in `$VISUAL` or `$EDITOR` (falling back to `nano` or `vi`).

**Examples:**

```bash
agy-at-home config t3
agy-at-home config list
agy-at-home config set AGY_AT_HOME_WINDOW 15
agy-at-home config unset AGY_AT_HOME_WINDOW
agy-at-home config path
agy-at-home config edit
```

**Exit codes:** `0` success, `1` key unset (`get`) or no editor found (`edit`), `2` invalid key/value/args.

---

### `browser`

```bash
agy-at-home browser [show|list|use|reset|open|restart|stop]
```

Inspects and controls the browser used by the bridge: a Chromium-based browser driven by `agent-browser`, or [Ardia](setup.md#ardia) driven by its own `ardia browse` command.

- `browser` / `browser show`: shows the browser that is actually running (read from the process, since Brave and others report themselves as "Chrome"), the configured one if it differs, the profile directory, CDP port, and whether it is running.
- `browser list`: lists installed Chromium-based browsers on `PATH` and marks the one in use.
- `browser use NAME|PATH [--no-restart]`: checks the executable exists, saves `AGY_AT_HOME_BROWSER`, and restarts the bridge browser with it. It doesn't restart while a chat is running (run `browser restart` afterwards), with `--no-restart`, or when the browser on the port wasn't started by AGY at Home. Running agents (T3 Code, Zed) use the new browser from their next chat. A new browser can't read the old one's saved Google login, so you may need `browser open` to sign in again.
- `browser use ardia` (or the path to Ardia's launcher): sets `AGY_AT_HOME_DRIVER=ardia` and `AGY_AT_HOME_BROWSER` to Ardia's launcher. Chats then run in Ardia through `ardia browse`; sign in to Google there with `browser open`. `show`, `list`, `status` and `doctor` describe Ardia, and `stop` and `restart` leave it alone.
- `browser reset`: removes `AGY_AT_HOME_BROWSER` and `AGY_AT_HOME_DRIVER` (returns to auto-detect and `agent-browser`).
- `browser open [URL]`: starts the bridge browser if needed and opens `URL` (default `https://gemini.google.com`) in a new tab, e.g. to sign in again.
- `browser stop`: stops only the browser started by AGY at Home (matching its profile directory and CDP port). Refuses to kill a browser it did not start (externally attached).
- `browser restart`: stops the AGY at Home bridge browser and starts it again (refuses to kill an externally attached browser).

**Examples:**

```bash
agy-at-home browser
agy-at-home browser list
agy-at-home browser use brave-browser
agy-at-home browser use ardia
agy-at-home browser open
agy-at-home browser restart
```

**Exit codes:** `0` success, `1` binary not found, failed to start, or refused to stop an attached browser, `2` usage error.

---

### `account`

```bash
agy-at-home account [show|use EMAIL|reset]
```

Inspects or changes `AGY_AT_HOME_ACCOUNT`.

- `account` / `account show`: shows the configured account and (if the bridge browser is running) the currently signed-in Google account.
- `account use EMAIL`: verifies `EMAIL` with `bridge.probe_account` when the browser is running, then saves `AGY_AT_HOME_ACCOUNT`.
- `account reset`: removes `AGY_AT_HOME_ACCOUNT` so AGY at Home uses the browser's default account.

**Examples:**

```bash
agy-at-home account
agy-at-home account use you@gmail.com
agy-at-home account reset
```

**Exit codes:** `0` success, `1` live verification failed, `2` invalid email or usage error.

---

### `model`

```bash
agy-at-home model [best|deep|fast|auto|code]
```

Shows or sets the default Gemini model (`AGY_AT_HOME_MODEL`) for `ask` and `acp`. Without arguments, shows the current model and all allowed values.

`best` is the default. At the start of every chat the bridge reads which Google account is signed in and tries Neon ("Deeper analysis"). If Gemini asks to upgrade, it uses Auto and remembers that account as free for 6 hours (in `~/.cache/agy-at-home/accounts.json`), then tries Neon again. So signing out of a Pro account and into a free one, or a plan running out, needs no change. `deep` always means Neon and fails with exit 5 on an account without a paid plan. Running agents pick up a change from their next new session.

**Examples:**

```bash
agy-at-home model
agy-at-home model fast
agy-at-home model auto
```

**Exit codes:** `0` success, `2` unknown model or usage error.

---

### `connector`

```bash
agy-at-home connector [show | name NEW]
```

- `connector` / `connector show`: prints the saved connector name, MCP Server URL (`<PUBLIC_URL>/mcp`), and the step-by-step instructions to add the custom app in Gemini. Never prints the server passphrase (use `agy-at-home server passphrase` to view it).
- `connector name NEW`: saves `AGY_AT_HOME_CONNECTOR=NEW` and reminds you to rename the custom app to match in Gemini.

**Examples:**

```bash
agy-at-home connector
agy-at-home connector name "Work Laptop"
```

**Exit codes:** `0` success, `2` usage error.

---

## Server & tunnel

### `server`

```bash
agy-at-home server status|start|stop|restart|logs|passphrase [NEW]
```

Controls the MCP server systemd user unit (`agy-at-home-server`, plus `agy-at-home-tunnel` if installed).

- `status`, `start`, `stop`, `restart`: manage the systemd user service(s). `start` and `restart` run `reset-failed` first.
- `logs [journalctl flags]`: prints recent journald logs for the server unit(s).
- `passphrase [NEW]`: prints the current OAuth passphrase, or sets a new one (mode `600`) and restarts the server.

**Examples:**

```bash
agy-at-home server status
agy-at-home server restart
agy-at-home server passphrase
```

**Exit codes:** `0` success (or `systemctl`/`journalctl` exit code), `1` passphrase file unreadable, `2` usage error.

---

### `tunnel`

```bash
agy-at-home tunnel [status|up|url]
```

Inspects or starts the public HTTPS tunnel (Tailscale Funnel or Cloudflare Tunnel).

- `tunnel` / `tunnel status`: shows tunnel type, public URL, state (`BackendState` for Tailscale or systemd unit state for Cloudflare), and whether the Tailscale Funnel mapping is present.
- `tunnel up`: brings up Tailscale (via `setup.ensure_tailscale_running`, without prompting for `sudo`) or restarts the `agy-at-home-tunnel` user unit for Cloudflare.
- `tunnel url`: prints the public HTTPS URL (exits `1` if not configured).

**Examples:**

```bash
agy-at-home tunnel
agy-at-home tunnel up
agy-at-home tunnel url
```

**Exit codes:** `0` success, `1` not configured, daemon down, or failed to start, `2` usage error.

---

### `logs`

```bash
agy-at-home logs [server|browser|setup] [-n N] [-f]
```

Views logs for the MCP server (default), the bridge browser, or setup tunnel commands.

- `server`: `journalctl --user -u agy-at-home-server`.
- `browser`: `~/.cache/agy-at-home/browser.log`.
- `setup`: Tailscale setup/tunnel logs (`tailscale-up.log`, `tailscale-funnel.log`) in `~/.cache/agy-at-home/`.
- `-n N`, `--lines N`: number of recent lines to display (default `60`).
- `-f`, `--follow`: stream new log lines.

**Examples:**

```bash
agy-at-home logs
agy-at-home logs browser -n 100
agy-at-home logs server -f
agy-at-home logs setup
```

**Exit codes:** `0` success, `1` log file not found, `2` usage error.

---

## Maintenance

### `update`

```bash
agy-at-home update [--check] [--to vX.Y.Z | --main] [-f|--force] [-y|--yes] [--agent]
```

Updates the clone AGY at Home was installed from to the latest release (or `--to vX.Y.Z`, or the latest `main` with `--main`), reinstalls with the same prefix, refreshes the agent skill, and restarts the server if it is running. It refuses to touch a clone with uncommitted changes, a branch other than `main`, or commits that are not on GitHub, and prints the git commands to fix that. Full details: [update.md](update.md).

| Option | Meaning |
|--------|---------|
| `--check` | only compare the installed version with the latest release |
| `--to vX.Y.Z` | install that release |
| `--main` | install the latest commit on `main` |
| `-f`, `--force` | reinstall even when already on the target |
| `-y`, `--yes` | don't ask "Update X -> Y? [Y/n]" |
| `--agent` | for coding agents: implies `--yes`, never asks for a sudo password (also `AGY_AT_HOME_AGENT=1`) |

**Examples:**

```bash
agy-at-home update --check
agy-at-home update
agy-at-home update --to v0.7.0
agy-at-home update --agent
```

**Exit codes:** `0` updated or already up to date, `1` update available (`--check` only), `2` bad usage or no terminal without `--yes`/`--agent`, `10` needs sudo in agent mode (the user runs the printed command, then the agent runs `update --agent` again), `12` error.

---

### `completion`

```bash
agy-at-home completion bash|zsh|fish
```

Prints a shell completion script covering all `agy-at-home` commands and subcommands.

**Examples:**

```bash
eval "$(agy-at-home completion bash)"
eval "$(agy-at-home completion zsh)"
agy-at-home completion fish | source
```

**Exit codes:** `0` success, `2` missing or unsupported shell.

---

### `version`

```bash
agy-at-home version [--check]
agy-at-home --version | -V
```

Prints the installed version (`agy-at-home <version>`). With `--check`, delegates to `agy-at-home update --check`.

---

### `uninstall`

```bash
agy-at-home uninstall [--yes] [--keep-config]
```

Removes AGY at Home systemd user units, Tailscale Funnel mapping created by setup, cache/state folders, and installed binaries. Never run with `sudo`.

- `-y`, `--yes`: skip the confirmation prompt.
- `--keep-config`: keep `~/.config/agy-at-home` (config, `server.env`, browser profile).

**Exit codes:** `0` removed (or cancelled), `1` completed with warnings or interrupted, `2` non-interactive without `--yes` or usage error.

---

### `help`

```bash
agy-at-home help [COMMAND]
agy-at-home <COMMAND> --help
```

Shows the grouped command overview, or detailed help for any command. Unknown commands print a `Did you mean` suggestion and exit `2`.
