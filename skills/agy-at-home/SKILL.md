---
name: agy-at-home
description: Use AGY at Home, which runs the Gemini web app as a coding agent on this machine. Use it to ask Gemini about a project folder (`agy-at-home ask`), to set it up or repair it for the user (`agy-at-home setup --agent`), and to check or change its settings (browser, Google account, model, server, tunnel, update, uninstall).
---

<!-- agy-at-home skill: installed by agy-at-home's install.sh; `agy-at-home uninstall` removes it. -->

# AGY at Home

`agy-at-home` drives the Gemini web app in a browser on this machine. Gemini reads and edits files here through the user's own MCP server, which is reached over a public HTTPS tunnel. Everything is one command: `agy-at-home <command>`. Run `agy-at-home help <command>` for any command's options.

## Before anything else

Run `agy-at-home status`. It prints, without changing anything:
- setup progress (steps done out of 7, next step)
- server state and local health
- public URL and tunnel state
- browser, Google account, model and connector name

If setup is not finished, finish it (next section) before asking questions.

## Set it up or repair it

Before a first setup, show the user this warning word for word (setup prints it too, under "Tell the user before going on"):

> **Use at your own risk.** AGY at Home drives the Gemini web app with automation. That's a legal gray area and may go against Google's terms, so Google could limit, suspend or ban the Google account you use with it. Proceed with caution. Safer: add a throwaway Google account as a family member of your Google AI Pro plan (it shares the plan's Gemini limits) and use that account here, and use a different browser from your everyday one so the two don't interfere.

Run `agy-at-home setup --agent`. Allow it at least 5 minutes. Then go by the exit code:

| Exit | What to do |
|------|------------|
| 0 | Done. Run `agy-at-home config` and show the user the output. |
| 10 | Show the user the command printed under "Tell the user". Ask them to run it in their own terminal. Wait until they say done, then run `agy-at-home setup --agent` again. |
| 11 | Copy every line from "Tell the user" to the end of the block to the user, word for word. Wait until they say done, then run it again. |
| 12 | Run `agy-at-home doctor`, show the user the output, and stop. |
| other | Show the user the output and stop. |

If the same exit code repeats 3 times with the same message, show the user the output and stop.

If `agy-at-home` is not installed, run:

```bash
cd ~ && (test -d agy-at-home || git clone https://github.com/Wizhill05/agy-at-home.git) && cd agy-at-home && git pull --ff-only && AGY_AT_HOME_AGENT=1 ./install.sh --yes
```

Exit 10 there means the same as above. Then run `agy-at-home setup --agent`.

## Ask Gemini about a folder

```bash
agy-at-home ask -q -C /path/to/project "your question"
git diff | agy-at-home ask -q "review this diff for bugs"
agy-at-home ask -q -c "follow-up question"      # continue the last session in this folder
```

- The answer goes to stdout. `-q` hides progress lines.
- Answers can take several minutes; allow up to 60 minutes for big tasks.
- Gemini can change files in the folder. Ask for changes only when the user wants them, then check `git diff`.
- The default model, `best`, uses Neon when the signed-in Google account has a paid plan and Auto when it doesn't, so you rarely need `-m`. `-m fast` is quicker.

`ask` exit codes:

| Exit | Meaning |
|------|---------|
| 0 | answered |
| 1 | timeout, browser error or account mismatch |
| 3 | Gemini had no tools; run `agy-at-home doctor` |
| 5 | model not on this account's plan; drop `-m` (the default `best` adapts) or use `-m auto` |
| 6 | connector missing in Gemini; run `agy-at-home connector` and show the user the steps |
| 7 | usage limit reached; tell the user and stop |
| 8 | server or tunnel down; run `agy-at-home tunnel up`, then `agy-at-home server restart` |

## Change settings

| Task | Command |
|------|---------|
| Show or pick the browser | `agy-at-home browser`, `agy-at-home browser list`, `agy-at-home browser use NAME` (`use ardia` for the Ardia browser) |
| Open the browser (for example to sign in again) | `agy-at-home browser open` |
| Google account | `agy-at-home account`, `agy-at-home account use EMAIL` |
| Default model | `agy-at-home model`, `agy-at-home model auto` |
| Connector URL and steps for the user | `agy-at-home connector` |
| Any setting | `agy-at-home config list`, `agy-at-home config set KEY VALUE`, `agy-at-home config unset KEY` |
| Server | `agy-at-home server status`, `agy-at-home server restart`, `agy-at-home logs server` |
| Tunnel | `agy-at-home tunnel status`, `agy-at-home tunnel up` |
| Full check | `agy-at-home doctor` (add `--live` for an end-to-end test question) |
| Update | `agy-at-home update --check`, then `agy-at-home update --agent` (exit 10 means the same as in setup) |
| Uninstall | Only when the user asks. It can need sudo, so ask the user to run `agy-at-home uninstall` in their own terminal. |

## Rules

- Never run `sudo` yourself, and never type a password. The user runs sudo commands in their own terminal.
- Never show, ask for, or guess the server passphrase or any token. The user sees the passphrase with `agy-at-home server passphrase` in their own terminal.
- Never edit files under `~/.config/agy-at-home` by hand; use `agy-at-home config`.
- Never run `agy-at-home setup` without `--agent`.
- Don't stop or kill a browser you didn't start. `agy-at-home browser stop` refuses to stop one it didn't start.
