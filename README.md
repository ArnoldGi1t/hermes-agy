# neon-acp

**Run the Gemini web app as an agent in your coding tool.** neon-acp is a small [Agent Client Protocol](https://agentclientprotocol.com) (ACP) agent that sits in front of [fatypc](https://github.com/Wizhill05/fatypc)'s Gemini bridge. Your ACP client, such as [T3 Code](https://github.com/pingdotgg/t3code), sees "Gemini Neon" as one more provider. You can open a thread with it or hand it a subagent task, and you watch its progress, its tool calls and its answer live in that thread, the same as any other agent.

Without it, `ask-gemini` runs in a terminal and its work is invisible to your coding tool until it prints an answer.

## How it works

```
ACP client (T3 Code)  ──stdio/JSON-RPC──▶  neon_acp.py  ──runs──▶  ask-gemini -C <thread folder>
        ▲                                     │                       │ opens Gemini in Chrome,
        │ progress, tool rows, answer          │ tails                 │ attaches the fatypc connector
        └──────────────────────────────────────┘                       ▼
                                   fatypc state/activity.jsonl  ◀──  Gemini's tool calls (fatypc MCP server)
```

- Each prompt runs `ask-gemini` once in the session's folder. It opens a new Gemini chat in Chrome, and neon-acp closes that tab when the turn ends (answered, failed or cancelled), so tabs don't pile up.
- Follow-ups open a new chat too, and the prompt lists the session's earlier question and answer files (`.gemini/questions/qN.md`, `.gemini/answers/qN.md`, up to the last 6). Gemini reads them for context. To keep one chat open for follow-ups instead, set `NEON_ACP_WINDOW` (see [Configuration](#configuration)).
- `ask-gemini`'s progress lines appear as reasoning. The answer appears as the reply, with the Gemini chat link at the end.
- With the small [fatypc patch](fatypc-activity-log.patch) ([setup step 5](docs/setup.md#5-tool-rows-recommended)), the fatypc server logs every tool call, and neon-acp shows them as tool rows: commands, file reads, searches, and edits as diffs. Each call is matched to a session by the paths it touches, so two threads in different folders don't see each other's calls.
- Session state is saved to disk, so follow-ups still work when the client restarts the agent process between turns (T3 Code does this). The agent supports `session/load`.
- Cancelling a turn kills `ask-gemini` and closes its tab.
- Models: `neon` (Deeper analysis, the default), `hydrogen` (Fast) and `auto` (whatever the Gemini UI has selected).

## Setup

neon-acp is the last of four pieces. A new install needs all of them:

1. **[fatypc](https://github.com/Wizhill05/fatypc)**, an MCP server that gives Gemini file and shell tools on your machine, reachable at a public https URL.
2. **The Fatypc connector** added to your Gemini account.
3. **The bridge**: fatypc's `ask-gemini` and `gemini-inbox`, [agent-browser](https://www.npmjs.com/package/agent-browser), and a Chromium-based browser signed in to Google.
4. **neon-acp**, registered with your ACP client.

**Follow the [setup guide](docs/setup.md).** It covers each piece in order, with browser setup for desktops, headless servers and browsers you already run, and a troubleshooting table. It also has a prompt you can paste into a coding agent to do the setup for you.

If you already have fatypc and `ask-gemini` working:

```bash
git clone https://github.com/Wizhill05/neon-acp.git && cd neon-acp
./install.sh            # installs ~/.local/bin/neon-acp, creates ~/.config/neon-acp/config, runs the doctor
neon-acp doctor --live  # sends Gemini a one-word test question through the whole chain
neon-acp config t3      # prints the T3 Code provider entry (or: config zed)
```

`neon-acp doctor` checks every piece: the fatypc service, its local and public URLs, the activity log, `gemini-inbox` on fatypc's `PATH`, `ask-gemini`, agent-browser, the browser and display, and whether your client knows about neon-acp. Each problem comes with the command that fixes it.

Requirements: Linux with systemd, Python 3.10 or newer (neon-acp itself uses only the standard library), and a Google account whose Gemini web app has the Neon model and custom connectors.

## Use

- **New thread:** pick Gemini Neon as the model and type.
- **From another agent (T3 Code):**
  ```
  delegate_task(task: "<brief>", role: "review",
                target: { providerInstanceId: "gemini-neon", model: "neon" })
  ```
- **Follow-up:** send another message to the same thread.
- **Stop:** interrupt the thread, or `task_cancel` a delegated task.

## Configuration

Settings go in `~/.config/neon-acp/config` as `KEY=VALUE` lines, or in the agent's environment (the environment wins). Every line is passed on to `ask-gemini` too, so the bridge's `GEMINI_*` browser settings (account, browser command, profile, display, debugging port) live in the same file. [config.example](config.example) documents them all. The neon-acp settings:

| Variable | Default | What it sets |
|---|---|---|
| `NEON_ACP_PATH` | | Folders put in front of `PATH`, for clients started with a short `PATH` |
| `NEON_ACP_ASK` | `ask-gemini` on `PATH` | The `ask-gemini` command |
| `NEON_ACP_FATYPC_UNIT` | `fatypc` | The fatypc systemd user unit, used to find its folder and settings |
| `NEON_ACP_FATYPC_DIR` | the unit's folder, else `~/fatypc` | The fatypc checkout |
| `NEON_ACP_ACTIVITY` | `<fatypc STATE_DIR>/activity.jsonl` | fatypc's activity log |
| `NEON_ACP_STATE` | `~/.cache/neon-acp` | Saved sessions and `proxy.log` (every method the client calls) |
| `NEON_ACP_ACTIVE` | `~/.cache/neon-acp/active` | Markers for runs in progress, used to match tool calls to sessions |
| `NEON_ACP_TIMEOUT` | `3600` | Seconds `ask-gemini` waits for an answer |
| `NEON_ACP_WINDOW` | `0` | `0`: one chat per prompt, tab closed after each turn. Above `0`: minutes one chat stays open and takes follow-ups (the tab stays open that long) |
| `NEON_ACP_CDP_PORT` | `$GEMINI_CDP_PORT` or `9226` | The browser's debugging port, used to close tabs |
| `NEON_ACP_BROWSER` | `$GEMINI_AGENT_BROWSER` or `agent-browser` | Fallback for closing a tab when the chat URL isn't known yet |
| `NEON_ACP_CONFIG` | `~/.config/neon-acp/config` | The config file itself |

## Limits

- **One task per folder.** A new Gemini task in a folder closes the previous chat for that folder, so don't run two Neon threads in the same folder at once.
- **Edits requested by agents.** T3 Code labels messages sent by another agent as not coming from the user. Gemini then often refuses to change files. Messages you type yourself work normally. For agent-driven edits, run `ask-gemini` directly.
- **Cancel may not stop Gemini.** Closing the tab usually ends the turn, but a tool call Gemini already started can still finish, so check the folder for late changes.
- **The fatypc folder is hidden from Gemini.** Threads inside the fatypc checkout won't work.
- **Tool calls with no path** (for example `date` run in the default folder) can only be matched when a single Neon run is active. While two runs are active, they are hidden.
- **The activity log records tool arguments,** including up to 4,000 characters of file contents that Gemini writes. It's stored with the fatypc state, which Gemini can't read, but anyone with your user account can.

## Tests

```bash
python3 -m unittest discover -s tests
```

The tests drive the agent over stdio with a fake `ask-gemini`, so they need no browser or network. They cover streaming, tool rows, session resume in a new process, follow-up context, tab closing, follow-up-window mode, matching tool calls in concurrent sessions, error reporting, cancel, the config file, finding fatypc's activity log, and the `doctor` and `config` commands.

## License

MIT, see [LICENSE](LICENSE).
