# Updating AGY at Home

`agy-at-home update` fetches the latest release (or `main`), reinstalls the package with the same `PREFIX` you installed with, and restarts the MCP server if it is running.

## How it works

1. **Locate the source checkout:** uses the parent of `AGY_AT_HOME_SERVER_DIR` from `~/.config/agy-at-home/config` if its `origin` remote is `Wizhill05/agy-at-home` (HTTPS or SSH; the old `neon-acp` remote name is also accepted). If none is found, clones into `~/.local/share/agy-at-home/src` and saves its `server/` folder as `AGY_AT_HOME_SERVER_DIR`.
2. **Safety check:** refuses to run (exit `12`) if the checkout has uncommitted changes to tracked files or local commits on a branch other than `main` (or an untagged detached `HEAD`). Your changes are never discarded.
3. **Fetch and check out:** runs `git fetch --tags origin` and checks out the target release tag (`git checkout --detach vX.Y.Z`) or updates `main` (`git checkout main && git pull --ff-only`), printing the version change and up to 20 commit subjects.
4. **Reinstall:** runs `./install.sh --yes` with the same `PREFIX` as the running installation (`/usr/local` by default, or your custom `PREFIX` such as `~/.local`). For `/usr/local` installs, interactive runs prompt for `sudo`; in agent mode without passwordless `sudo`, it exits `10` with a single shell command for you to run.
5. **Restart the MCP server:** if `agy-at-home-server.service` is active, restarts it via `systemctl --user restart` and waits for `http://127.0.0.1:<PORT>/health` (using `PORT` from `~/.config/agy-at-home/server.env`).

## Flags

| Flag | What it does |
|---|---|
| `--check` | Print installed version and latest release tag without installing anything. Queries the GitHub Releases API (10 s timeout, honours proxy settings) and falls back to `git ls-remote --tags`. |
| `--to vX.Y.Z` | Install a specific release tag (e.g. `agy-at-home update --to v0.7.0`). |
| `--main` | Update to the latest commit on the `main` branch instead of a release tag. |
| `-f`, `--force` | Reinstall even if already on the target version. |
| `-y`, `--yes` | Skip the `Update X.Y.Z -> A.B.C? [Y/n]` confirmation prompt. |
| `--agent` | Non-interactive agent mode (implies `--yes`; also enabled by `AGY_AT_HOME_AGENT=1`). |
| `-h`, `--help` | Print usage, examples, and exit codes. |

When stdin is not a terminal and neither `--yes` nor `--agent` is set, `agy-at-home update` prints what it would do and exits `2`. Never run `agy-at-home update` with `sudo`.

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Updated, or already up to date |
| `1` | Update available (only with `--check`) |
| `2` | Bad usage, non-interactive without `--yes`/`--agent`, or run as root |
| `10` | Needs `sudo` in agent mode — run the printed command in your own terminal |
| `12` | Error (network/git failure, dirty checkout, install or health check failure) |

## Manual fallback

If you prefer to update by hand from your clone:

```bash
cd /path/to/agy-at-home
git fetch --tags origin
git pull --ff-only           # or: git checkout --detach v0.7.0
./install.sh                 # or: PREFIX=~/.local ./install.sh
agy-at-home server restart   # if the MCP server is running
agy-at-home doctor
```
