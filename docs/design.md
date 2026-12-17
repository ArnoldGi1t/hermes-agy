# AGY at Home: design

This is the contract between the parts of the repo. Read it before changing names, files, settings or
the interfaces between the server, the bridge, the runner, the ACP agent and the CLI.

AGY at Home lets a chat model that only lives in the Gemini web app work like a coding agent on your
machine. It is not affiliated with Google. Name Google's products only where the code has to talk to
them (URLs, UI labels the bridge clicks) or where prose says what the project works with.

## Parts

```
 agy-at-home ask (terminal) ─┐
                             ├─▶ runner ──runs──▶ bridge (agy_at_home/bridge.py) ──CDP──▶ browser ──▶ gemini.google.com
 ACP client ──▶ agy-at-home acp ─┘    ▲                                                                    │ tool calls
                                      │ tails activity.jsonl                                               ▼
                                      └────────────── server (server/server.py, MCP) ◀── public https URL ◀─┘
                                                           │ answers via agy-at-home-inbox (run by the model)
```

| Part | Path | Python | Notes |
|---|---|---|---|
| Server | `server/` (`server.py`, `pyproject.toml`, `uv.lock`, `install.sh`, `run.sh`, `serve.sh`) | 3.12+, uv, deps `mcp`, `uvicorn` | MCP server with file and shell tools. Hides its own folder (`server/`) from the model. Writes the activity log itself (no patch). |
| Package | `agy_at_home/` | 3.10+, standard library only | Bridge, runner, ACP agent, CLI, doctor, config. Imported by the `agy-at-home` launcher. |
| Launcher | `bin/agy-at-home` | 3.10+ | Finds the package (installed lib dir, or the repo) and calls `agy_at_home.cli.main`. |
| Inbox | `bin/agy-at-home-inbox` | 3.10+, standalone | Run by the model through `run_command` to hand in answers and wait for follow-ups. Imports nothing from the package. |
| Installer | `install.sh` | sh | Installs the launcher, package and inbox root-owned (default) and can set up the server. |

## Names

Never use "neon", "hydrogen", "gemini" or "fatypc" in identifiers, file or folder names, commands,
settings, units or session ids. Exceptions are only the places where the code has to match Google's
site: `https://gemini.google.com/...` URLs, the server's allowed origin, and the UI labels the
bridge reads or clicks ("Deeper analysis", "Everyday help", "Auto", "Enter a prompt for Gemini",
"Open mode picker", "Google Account", "Allow once", "Let Gemini use", "Task").

| Old | New |
|---|---|
| repo `neon-acp`, `fatypc` | repo `agy-at-home` (GitHub `Wizhill05/agy-at-home`) |
| `neon-acp` command | `agy-at-home` (subcommands below). Never `agy`: that is Google Antigravity's CLI. |
| `ask-gemini` | `agy-at-home bridge` (same flags as before) |
| `gemini-inbox` | `agy-at-home-inbox` |
| `neon_acp.py` | `agy_at_home/acp.py` and friends |
| ACP agentInfo `gemini-neon` / "Gemini Neon" | `agy-at-home` / "AGY at Home" |
| models `neon`, `hydrogen`, `auto` (`deep`, `fast` aliases) | `deep` ("Deeper analysis"), `fast` ("Everyday help"), `auto` (the web app's "Auto" mode). The bridge still accepts `neon`/`hydrogen` as hidden aliases for old scripts. Default `deep`. |
| ACP session ids `neon-<hex>` | `agyh-<hex>` |
| project folder `.gemini/` (`questions/`, `answers/`, `bridge.json`, `.bridge.lock`) | `.agy-at-home/` (same contents) |
| agent-browser session `gb-<sha1(path)[:8]>` | `agyh-<sha1(path)[:8]>` |
| `fatypc-chrome.log` (temp dir) | `browser.log` in the cache folder (`~/.cache/agy-at-home`) |
| browser profile `~/.config/fatypc/chrome-profile` | `~/.config/agy-at-home/browser-profile` |
| connector name default `Fatypc` (typed `@Fatypc`) | `AGY at Home` (typed `@AGY`) |
| `~/.config/neon-acp/config` | `~/.config/agy-at-home/config` |
| `~/.config/fatypc/env` | `~/.config/agy-at-home/server.env` |
| server `STATE_DIR` default `<checkout>/state` | `~/.local/state/agy-at-home` |
| `~/.cache/neon-acp/` (`sessions/`, `active/`, `proxy.log`) | `~/.cache/agy-at-home/` (`sessions/`, `active/`, `agent.log`) |
| units `fatypc.service`, `fatypc-tunnel.service` | `agy-at-home-server.service`, `agy-at-home-tunnel.service` |
| background units `mcp-bg-<name>` | `agy-at-home-bg-<name>` |
| optional virtual display unit (setup guide) | `agy-at-home-display.service` |
| MCP server name `fatypc`, login page "Authorize fatypc" | `agy-at-home`, "Authorize AGY at Home" |
| T3 provider instance `gemini-neon` (suggested) | `agy-at-home` |

### Settings

Agent, CLI and bridge settings are read from the environment, then from `~/.config/agy-at-home/config`
(`KEY=VALUE`; the environment wins; `~` expanded in each `:`-separated part; values in it are exported
to the bridge process). There are no fallbacks to the old names.

| Setting | Default | Was |
|---|---|---|
| `AGY_AT_HOME_CONFIG` | `~/.config/agy-at-home/config` | `NEON_ACP_CONFIG` |
| `AGY_AT_HOME_PATH` | | `NEON_ACP_PATH` (folders put in front of `PATH`) |
| `AGY_AT_HOME_CACHE` | `~/.cache/agy-at-home` | `NEON_ACP_STATE` (+ `NEON_ACP_ACTIVE`, now `<cache>/active`) |
| `AGY_AT_HOME_BRIDGE` | `[sys.executable, "-I", <package>/bridge.py]` | `NEON_ACP_ASK`. A command (split on spaces) that takes the bridge's flags; tests point it at a fake. |
| `AGY_AT_HOME_SERVER_UNIT` | `agy-at-home-server` | `NEON_ACP_FATYPC_UNIT` |
| `AGY_AT_HOME_SERVER_DIR` | the unit's `WorkingDirectory` | `NEON_ACP_FATYPC_DIR` (the `server/` folder) |
| `AGY_AT_HOME_SERVER_ENV` | the unit's `EnvironmentFile`, else `~/.config/agy-at-home/server.env` | (new) |
| `AGY_AT_HOME_ACTIVITY` | `<server STATE_DIR>/activity.jsonl` | `NEON_ACP_ACTIVITY` |
| `AGY_AT_HOME_MODEL` | `deep` | (new; `deep`, `code`, `fast`, or `auto`) |
| `AGY_AT_HOME_TIMEOUT` | `3600` | `NEON_ACP_TIMEOUT` |
| `AGY_AT_HOME_WINDOW` | `0` | `NEON_ACP_WINDOW` |
| `AGY_AT_HOME_ACCOUNT` | browser default | `GEMINI_ACCOUNT` |
| `AGY_AT_HOME_CONNECTOR` | `AGY at Home` | `GEMINI_APP_NAME` |
| `AGY_AT_HOME_CDP_PORT` | `9226` | `GEMINI_CDP_PORT`, `NEON_ACP_CDP_PORT` |
| `AGY_AT_HOME_BROWSER` | first of google-chrome, google-chrome-stable, chromium, chromium-browser | `GEMINI_CHROME` |
| `AGY_AT_HOME_BROWSER_PROFILE` | `~/.config/agy-at-home/browser-profile` | `GEMINI_CHROME_PROFILE` |
| `AGY_AT_HOME_BROWSER_ARGS` | | `GEMINI_CHROME_ARGS` |
| `AGY_AT_HOME_DISPLAY` | | `GEMINI_DISPLAY` |
| `AGY_AT_HOME_AGENT_BROWSER` | `agent-browser` | `GEMINI_AGENT_BROWSER`, `NEON_ACP_BROWSER` |
| `AGY_AT_HOME_STRIP_PROXY` | off | `GEMINI_STRIP_PROXY` |

Server settings, in `~/.config/agy-at-home/server.env` (written by `server/install.sh`): `PUBLIC_URL`,
`PORT` (8791), `ACCESS`, `WORKSPACE`, `ALLOW_NETWORK`, `STATE_DIR`, `PATH`, and
`AGY_AT_HOME_HIDDEN` / `AGY_AT_HOME_READONLY` / `AGY_AT_HOME_WRITABLE` (were `FATYPC_*`).
The server hides `server/`, `STATE_DIR`, the whole `~/.config/agy-at-home` folder (agent config,
server settings and the browser profile with its Google cookies) and `~/.cloudflared` from the model.

## Interfaces

### Bridge command line (`agy-at-home bridge`, `agy_at_home/bridge.py` run as a script)

Same flags as the old `ask-gemini`: `-C DIR`, `--model deep|fast|auto` (plus hidden `neon`,
`hydrogen`), `--new`, `--inbox-only`, `--task`, `--window MIN`, `--timeout SEC`, `--account EMAIL`,
`--print-prompt`, question as arguments or on stdin. The answer goes to stdout. Progress goes to stderr
as lines `[agy-at-home HH:MM:SS] <message>`, and the runner relies on these:

- `qN: ...` (for example `q3: opening a new chat for /path`): the question id.
- `chat: <url>` once the chat URL is known (`https://gemini.google.com/.../app/<hex>`).
- `open session (<url>)` when a question is queued into an already open chat.

Exit codes: `0` answered, `1` timeout / browser / account error, `2` usage error, `3` no tools after a
retry (quota), `4` `--inbox-only` found no open session.

`bridge.py` stays a self-contained script (standard library, no imports from the package) so it can run
as `python3 -I bridge.py`. The package imports these names from it, so keep them:

- `main(argv: list[str] | None = None) -> int`: the command line above (`agy-at-home bridge` calls it).
- `browser_session(project: Path) -> str`: the agent-browser session name for a project folder
  (`"agyh-" + sha1(str(project.resolve())).hexdigest()[:8]`); the runner uses it to close a tab.
- `STATE_FOLDER = ".agy-at-home"`, `MODELS` (model id -> Gemini UI label), `CDP_PORT`,
  `AGENT_BROWSER` (argv list), `browser_binary() -> str | None`, `PROFILE`.

### Inbox (`agy-at-home-inbox`)

Same subcommands as the old `gemini-inbox` (`answer <project> <qid>`, `wait <project>`), working on
`<project>/.agy-at-home/`. The bridge's prompt tells the model to run it by that name, so it must be on
the `PATH` the server gives the model's commands.

### Activity log

`<STATE_DIR>/activity.jsonl`, mode 600, rotated to `activity.jsonl.1` above 5 MB. One JSON object per
line: `{"id", "tool", "phase": "start", "args", "ts"}` then `{"id", "tool", "phase": "end", "ok",
"preview", "ts"}`. Arguments are cut to 4,000 characters, previews to 2,000.

### Runner (`agy_at_home/runner.py`)

Shared by the ACP agent and the CLI. One call runs one turn:

```python
async def run_turn(session: Session, text: str, sink: Sink) -> str   # "end_turn" or "cancelled"
def cancel(session: Session) -> None
```

`Session` holds `id`, `cwd`, `model`, `started`, `chat`, `qids` and is saved to
`<cache>/sessions/<id>.json` (ids match `[A-Za-z0-9_-]{1,64}`). The runner starts the bridge, writes the
question (with the follow-up note listing earlier `.agy-at-home/questions|answers/qN.md` files),
tails the activity log, attributes tool calls to the run (markers in `<cache>/active`, longest matching
folder wins, path-less calls only when one run is active), closes the tab when the turn ends (window 0),
and reports through the sink:

```python
class Sink:
    async def progress(self, line: str) -> None          # a bridge stderr line
    async def tool_start(self, rec: dict) -> None        # activity "start" record (plumbing filtered out)
    async def tool_end(self, rec: dict) -> None          # matching "end" record
    async def answer(self, text: str, chat: str | None) -> None
    async def failed(self, code: int, hint: str, stderr_tail: list[str], partial: str) -> None
```

### Command line (`agy-at-home`)

```
agy-at-home ask [-C DIR] [-m deep|fast|auto] [-c] [--chat] [--window MIN] [--timeout SEC]
                [--account EMAIL] [-q] [QUESTION...]       # question from args or stdin
agy-at-home acp                     # ACP agent over stdio; also what runs with no arguments and a non-tty stdin
agy-at-home doctor [--live]
agy-at-home config [t3|zed|all]
agy-at-home server status|start|stop|restart|logs|passphrase [NEW]
agy-at-home bridge [bridge flags]   # the bridge command line above
agy-at-home --version | --help
```

`ask`: the question comes from the arguments, from stdin, or both: piped input (a FIFO or a file, never
a terminal or `/dev/null`) is added to the question inside `<stdin>` tags. Answer on stdout only; progress and one line per tool call on stderr (`  read  path`,
`  $ command`, `  edit  path`, then ` ok` / ` failed`); `-q` hides them; `-c` continues the last `ask`
session for that folder (stored in `<cache>/cli-last/<sha1(dir)[:16]>`); `--chat` turns off Task mode
(on by default, as in the ACP agent). Exit codes are the bridge's, plus 130 after Ctrl-C (the run is
cancelled and its tab closed).

## Install layout

| What | Default (sudo) | `PREFIX=~/.local` (no sudo) |
|---|---|---|
| Package | `/usr/local/lib/agy-at-home/agy_at_home/` (root-owned) | `~/.local/lib/agy-at-home/agy_at_home/` |
| Launcher, inbox | `/usr/local/bin/agy-at-home`, `/usr/local/bin/agy-at-home-inbox` (root-owned) | `~/.local/bin/...` |
| Agent config | `~/.config/agy-at-home/config` (hidden from the model by the server) | same |
| Server | runs from the clone's `server/` folder, `.venv` there; settings `~/.config/agy-at-home/server.env`; state `~/.local/state/agy-at-home` | same |

Root-owned is the default because the ACP client and you run these files outside the server's sandbox,
and the model (no sudo) must not be able to replace them.

## Planned next

A control socket in `STATE_DIR` that replaces tailing the activity log: per-run keys passed by the
model on every tool call (attribution, a cancel that revokes the key, write limits per thread), live
tool events, and approval requests through ACP `session/request_permission`. See the issue tracker.
