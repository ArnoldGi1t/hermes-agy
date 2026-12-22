---
name: agy-at-home-hermes
description: Use AGY at Home from Hermes Agent via its native MCP tools (web_ai_ask, web_ai_status, web_ai_cancel, web_ai_sessions, web_ai_health) backed by Tailscale Funnel.
---

# AGY at Home for Hermes Agent

AGY at Home exposes the Gemini web app to Hermes Agent over MCP (`agy-at-home hermes-mcp`), reusing the local browser bridge, session persistence, and Tailscale Funnel-backed MCP server.

When registered in `~/.hermes/config.yaml` under `mcp_servers.agy_at_home`, Hermes auto-exposes these tools:

- `mcp__agy_at_home__web_ai_ask` — run a prompt against a local project folder (`cwd`, `model`, `session_id`, `task`, `wait_seconds`).
- `mcp__agy_at_home__web_ai_status` — inspect progress, recent tool calls, and the final answer for a `job_id` (supports `wait_seconds` up to 60s), or omit `job_id` to list active/recent jobs.
- `mcp__agy_at_home__web_ai_cancel` — cancel an active run by `job_id` or `session_id` and close its browser tab.
- `mcp__agy_at_home__web_ai_sessions` — list saved sessions from `~/.cache/agy-at-home/sessions/` so you can resume a thread.
- `mcp__agy_at_home__web_ai_health` — check Tailscale + Tailscale Funnel state, local/public MCP server health, browser/CDP status, account, default model, and connector name.

## Workflow

1. **Start a turn**: Call `mcp__agy_at_home__web_ai_ask` with `prompt`, `cwd` (target project directory), and optional `model` (`best`, `deep`, `code`, `fast`, or `auto`; default `best`).
   - For long tasks (web AI turns can take several minutes to an hour), pass `wait_seconds` (for example `60` or `120`) so the tool returns cleanly with `status: "running"` and a `job_id` instead of hitting a client timeout.
2. **Poll running jobs**: If `web_ai_ask` returns `status: "running"`, **do not** call `web_ai_ask` again for the same folder (only one active run per `cwd` is allowed). Poll `mcp__agy_at_home__web_ai_status` with the returned `job_id` (and `wait_seconds: 30` or `60`) until `status` is `"completed"`, `"failed"`, or `"cancelled"`.
3. **Continue a conversation**: Pass the previous `session_id` to `mcp__agy_at_home__web_ai_ask` for follow-up questions in the same thread. Use `mcp__agy_at_home__web_ai_sessions` to rediscover prior `session_id`s.
4. **Cancel a stuck or unwanted run**: Call `mcp__agy_at_home__web_ai_cancel` with `job_id` or `session_id`.
5. **Diagnose failures**: If any call fails with exit codes `3`, `5`, `6`, `7`, or `8`, call `mcp__agy_at_home__web_ai_health` first to inspect Tailscale Funnel, server reachability, and browser status before advising the user:
   - `3`: model had no tools after retry (connector off, quota, or server restarted).
   - `5`: model/mode unavailable on the signed-in Google account's plan (retry with `model: "best"` or `"auto"`).
   - `6`: connector missing in Gemini's `@` menu (user must connect `https://<machine>.<tailnet>.ts.net/mcp`).
   - `7`: usage limit reached (inform the user and stop).
   - `8`: local MCP server or Tailscale Funnel is down.

## Security & Safety Rules

- **Never run `sudo`** or ask the user to paste passwords. If a Tailscale or system fix requires `sudo`, print the exact command for the user to run in their own terminal.
- **Never ask for, display, or log passphrases or OAuth tokens.** The user views their server passphrase themselves with `agy-at-home server passphrase`.
- **Never read, edit, or delete files under `~/.config/agy-at-home/`.** Use `agy-at-home config` or ask the user to update settings.
- **One active run per folder (`cwd`).** Wait for completion or cancel before starting another run in the same directory.
