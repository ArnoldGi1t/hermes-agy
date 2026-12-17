"""Unit tests for `agy-at-home setup` (all external tools and browser calls mocked).

Run: python3 -m unittest tests.test_setup -v
"""

import io
import json
import os
import subprocess
import tempfile
import threading
import time
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

# Never pick up this machine's own MCP server (a sandboxed one changes the paths the model sees).
os.environ["AGY_AT_HOME_SERVER_UNIT"] = "agyh-test-no-such-unit"
os.environ["AGY_AT_HOME_SERVER_ENV"] = "/nonexistent/agy-at-home-test/server.env"
from unittest import mock

import agy_at_home
from agy_at_home import bridge, config, setup, system

CLI = Path(__file__).resolve().parent.parent / "bin" / "agy-at-home"


class SetupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agy-setup-test-"))
        self.home = self.tmp / "home"
        self.xdg_config = self.home / ".config"
        self.xdg_state = self.home / ".local" / "state"
        self.state_dir = self.xdg_state / "agy-at-home"
        self.config_dir = self.xdg_config / "agy-at-home"
        self.state_dir.mkdir(parents=True)
        self.config_dir.mkdir(parents=True)
        self.state_path = self.config_dir / "setup.json"
        self.config_path = self.config_dir / "config"
        self.env_patch = mock.patch.dict(
            os.environ,
            {
                "HOME": str(self.home),
                "XDG_CONFIG_HOME": str(self.xdg_config),
                "XDG_STATE_HOME": str(self.xdg_state),
                "AGY_AT_HOME_CONFIG": str(self.config_path),
                "AGY_AT_HOME_CONNECTOR": "",
                "AGY_AT_HOME_ACCOUNT": "",
                "AGY_AT_HOME_BROWSER_PROFILE": "",
                "NO_COLOR": "1",
            },
            clear=False,
        )
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

    def test_seven_steps_and_aliases(self):
        self.assertEqual(
            [s.name for s in setup.STEPS],
            ["requirements", "access_url", "server", "sign_in", "plan", "connector", "live_test"],
        )
        self.assertEqual(setup._resolve_step_index("1"), 0)
        self.assertEqual(setup._resolve_step_index("7"), 6)
        self.assertIsNone(setup._resolve_step_index("8"))
        self.assertEqual(setup._resolve_step_index("access"), 1)
        self.assertEqual(setup._resolve_step_index("public_url"), 1)
        self.assertEqual(setup._resolve_step_index("access_url"), 1)

    def test_load_state_migrates_04_files(self):
        # Both access + public_url done -> access_url
        self.state_path.write_text(json.dumps({
            "version": 1,
            "done": ["requirements", "access", "public_url", "server"],
            "answers": {"access_mode": "full", "public_url": "https://a.ts.net"},
            "completed": False,
        }))
        st = setup.load_state(self.state_path)
        self.assertEqual(st["done"], ["requirements", "access_url", "server"])
        self.assertEqual(st["answers"]["public_url"], "https://a.ts.net")

        # Only access done -> dropped, answers kept
        self.state_path.write_text(json.dumps({
            "version": 1,
            "done": ["requirements", "access"],
            "answers": {"access_mode": "sandbox", "workspace": "/tmp"},
            "completed": False,
        }))
        st2 = setup.load_state(self.state_path)
        self.assertEqual(st2["done"], ["requirements"])
        self.assertEqual(st2["answers"]["workspace"], "/tmp")

    def test_root_refusal_runs_before_status_and_tty(self):
        err = io.StringIO()
        with mock.patch("os.geteuid", return_value=0), \
             mock.patch.dict(os.environ, {"SUDO_USER": "aryan"}), \
             redirect_stderr(err):
            rc = setup.run_setup(
                status_only=True,
                state_path=self.state_path,
                config_path=self.config_path,
                is_tty=False,
            )
        self.assertEqual(rc, 2)
        self.assertIn("aryan", err.getvalue())

    def test_tailscale_status_url_derivation(self):
        sample = json.dumps({
            "BackendState": "Running",
            "Self": {"DNSName": "devbox.tail12345.ts.net."},
        })
        ok, dns, url = setup.parse_tailscale_status(sample)
        self.assertTrue(ok)
        self.assertEqual(dns, "devbox.tail12345.ts.net")
        self.assertEqual(url, "https://devbox.tail12345.ts.net")

        stopped = json.dumps({"BackendState": "Stopped", "Self": {"DNSName": "devbox.ts.net."}})
        ok2, dns2, _ = setup.parse_tailscale_status(stopped)
        self.assertFalse(ok2)
        self.assertEqual(dns2, "")

    def test_non_tty_exits_2_and_prints_steps(self):
        buf_out, buf_err = io.StringIO(), io.StringIO()
        with redirect_stdout(buf_out), redirect_stderr(buf_err):
            rc = setup.run_setup(
                state_path=self.state_path,
                config_path=self.config_path,
                is_tty=False,
            )
        self.assertEqual(rc, 2)
        self.assertIn("Requirements", buf_out.getvalue())
        self.assertIn("Connect Gemini (your part)", buf_out.getvalue())
        self.assertIn("interactive terminal", buf_err.getvalue())

    def test_cli_setup_non_tty_exits_2(self):
        env = dict(
            os.environ,
            HOME=str(self.home),
            XDG_CONFIG_HOME=str(self.xdg_config),
            XDG_STATE_HOME=str(self.xdg_state),
            AGY_AT_HOME_CONFIG=str(self.config_path),
            NO_COLOR="1",
        )
        r = subprocess.run(
            [str(CLI), "setup"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )
        self.assertEqual(r.returncode, 2)
        self.assertIn("interactive terminal", r.stderr)

    def test_resume_after_keyboard_interrupt_continues_at_same_step(self):
        calls: list[str] = []
        interrupted_once = False

        def make_step(name: str, title: str):
            def check(ctx):
                return (name in ctx.state["done"], "ok")

            def run(ctx):
                nonlocal interrupted_once
                calls.append(name)
                if name == "server" and not interrupted_once:
                    interrupted_once = True
                    raise KeyboardInterrupt
                ctx.answers[name] = "done"

            return setup.Step(name, title, check, run)

        fake_steps = [
            make_step("requirements", "Requirements"),
            make_step("access_url", "Access & public URL"),
            make_step("server", "MCP server"),
            make_step("sign_in", "Google sign-in"),
        ]

        with mock.patch.object(setup, "STEPS", fake_steps):
            out1 = io.StringIO()
            with redirect_stdout(out1):
                rc1 = setup.run_setup(
                    state_path=self.state_path,
                    config_path=self.config_path,
                    is_tty=True,
                )
            self.assertEqual(rc1, 130)
            self.assertIn("about 5 minutes", out1.getvalue())
            self.assertIn("Setup paused at step 3 (MCP server)", out1.getvalue())
            self.assertEqual(calls, ["requirements", "access_url", "server"])
            self.assertEqual(oct(self.state_path.stat().st_mode & 0o777), "0o600")

            saved = setup.load_state(self.state_path)
            self.assertEqual(saved["done"], ["requirements", "access_url"])
            self.assertFalse(saved["completed"])

            # Second run should skip steps 1-2 and resume at step 3.
            out2 = io.StringIO()
            with redirect_stdout(out2):
                rc2 = setup.run_setup(
                    state_path=self.state_path,
                    config_path=self.config_path,
                    is_tty=True,
                )
            self.assertEqual(rc2, 0)
            self.assertIn("Resuming setup (steps 1-2 done)", out2.getvalue())
            self.assertEqual(calls, ["requirements", "access_url", "server", "server", "sign_in"])
            final_state = setup.load_state(self.state_path)
            self.assertTrue(final_state["completed"])
            self.assertEqual(final_state["done"], ["requirements", "access_url", "server", "sign_in"])

    def test_a_redone_step_redoes_the_steps_after_it(self):
        calls: list[str] = []
        broken = {"access_url"}

        def make_step(name: str):
            return setup.Step(name, name.title(), lambda ctx: (name not in broken, "x"),
                              lambda ctx: calls.append(name))

        steps = [make_step(n) for n in ("requirements", "access_url", "server", "sign_in")]
        setup.save_state({"version": 1, "done": ["requirements", "access_url", "server", "sign_in"],
                          "answers": {}, "completed": True}, self.state_path)
        with mock.patch.object(setup, "STEPS", steps), redirect_stdout(io.StringIO()):
            rc = setup.run_setup(state_path=self.state_path, config_path=self.config_path, is_tty=True)
        self.assertEqual(rc, 0)
        self.assertEqual(calls, ["access_url", "server", "sign_in"])

    def test_restart_and_from_flags(self):
        calls: list[str] = []

        def make_step(name: str, title: str):
            def check(ctx):
                return (name in ctx.state["done"], "ok")

            def run(ctx):
                calls.append(name)
                ctx.answers[name] = f"val-{name}"

            return setup.Step(name, title, check, run)

        fake_steps = [
            make_step("requirements", "Requirements"),
            make_step("access_url", "Access & public URL"),
            make_step("server", "MCP server"),
        ]

        with mock.patch.object(setup, "STEPS", fake_steps):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(setup.run_setup(state_path=self.state_path, config_path=self.config_path, is_tty=True), 0)
            self.assertEqual(calls, ["requirements", "access_url", "server"])

            # --from access (alias of access_url) should skip requirements and redo access_url + server
            calls.clear()
            with redirect_stdout(io.StringIO()):
                rc = setup.run_setup(
                    from_step="access",
                    state_path=self.state_path,
                    config_path=self.config_path,
                    is_tty=True,
                )
            self.assertEqual(rc, 0)
            self.assertEqual(calls, ["access_url", "server"])

            # --restart should clear answers and redo all steps
            calls.clear()
            with redirect_stdout(io.StringIO()):
                rc = setup.run_setup(
                    restart=True,
                    state_path=self.state_path,
                    config_path=self.config_path,
                    is_tty=True,
                )
            self.assertEqual(rc, 0)
            self.assertEqual(calls, ["requirements", "access_url", "server"])

            # --status prints done/pending without needing a tty
            out_status = io.StringIO()
            with redirect_stdout(out_status):
                rc = setup.run_setup(
                    status_only=True,
                    state_path=self.state_path,
                    config_path=self.config_path,
                    is_tty=False,
                )
            self.assertEqual(rc, 0)
            self.assertIn("Requirements", out_status.getvalue())
            self.assertIn("done", out_status.getvalue())

    def test_requirements_single_batch_install_and_auto_recheck(self):
        state = {"version": 1, "done": [], "answers": {}, "completed": False}
        ctx = setup.SetupContext(
            state=state,
            state_path=self.state_path,
            config_path=self.config_path,
            input_fn=lambda _p: "",   # press Enter to accept default Y
        )
        checks = [
            [
                ("python", True, "python 3.12", True, ""),
                ("systemd", True, "systemd user session active", True, ""),
                ("node", True, "node v22", False, ""),
                ("agent-browser", True, "agent-browser 1.0", False, ""),
                ("uv", False, "uv not found", False, ""),
                ("bubblewrap", False, "bwrap not found", False, ""),
                ("browser", True, "browser (/usr/bin/google-chrome)", False, ""),
            ],
            [
                ("python", True, "python 3.12", True, ""),
                ("systemd", True, "systemd user session active", True, ""),
                ("node", True, "node v22", False, ""),
                ("agent-browser", True, "agent-browser 1.0", False, ""),
                ("uv", True, "uv 0.5", False, ""),
                ("bubblewrap", True, "bwrap (/usr/bin/bwrap)", False, ""),
                ("browser", True, "browser (/usr/bin/google-chrome)", False, ""),
            ],
        ]
        sudo_calls = []

        def fake_sudo(cmd, *, reason, confirm_fn=None):
            sudo_calls.append(cmd)
            self.assertIsNone(confirm_fn)
            return 0

        buf = io.StringIO()
        with mock.patch.object(setup, "_collect_requirements", side_effect=checks), \
             mock.patch.object(setup, "_detect_pkg_manager", return_value="pacman"), \
             mock.patch.object(setup.doctor, "_browser_binary", return_value="/usr/bin/google-chrome"), \
             mock.patch("shutil.which", side_effect=lambda x: "/usr/bin/curl" if x == "curl" else None), \
             mock.patch.object(system, "run_sudo", side_effect=fake_sudo), \
             mock.patch("subprocess.run", return_value=mock.Mock(returncode=0)) as sub_run, \
             redirect_stdout(buf):
            setup.run_requirements(ctx)

        self.assertEqual(sudo_calls, [["pacman", "-S", "--needed", "--noconfirm", "bubblewrap"]])
        sub_run.assert_called_once()
        self.assertIn("astral.sh/uv/install.sh", sub_run.call_args[0][0])
        self.assertIn(str(self.home / ".local" / "bin"), os.environ.get("PATH", ""))

    def test_requirements_snap_chromium_saves_browser_profile(self):
        state = {"version": 1, "done": [], "answers": {}, "completed": False}
        ctx = setup.SetupContext(state=state, state_path=self.state_path, config_path=self.config_path)
        all_ok = [
            ("python", True, "python 3.12", True, ""),
            ("systemd", True, "systemd user session active", True, ""),
            ("node", True, "node v22", False, ""),
            ("agent-browser", True, "agent-browser 1.0", False, ""),
            ("uv", True, "uv 0.5", False, ""),
            ("bubblewrap", True, "bwrap", False, ""),
            ("browser", True, "browser (/snap/bin/chromium)", False, ""),
        ]
        with mock.patch.object(setup, "_collect_requirements", return_value=all_ok), \
             mock.patch.object(setup.doctor, "_browser_binary", return_value="/snap/bin/chromium"), \
             redirect_stdout(io.StringIO()):
            setup.run_requirements(ctx)
        self.assertEqual(
            config.read_env_file(self.config_path).get("AGY_AT_HOME_BROWSER_PROFILE"),
            str(self.home / "agy-at-home-browser"),
        )
        self.assertEqual(bridge.profile_dir(), self.home / "agy-at-home-browser")

    def test_access_url_recommended_enter_picks_port_and_tailscale(self):
        state = {"version": 1, "done": [], "answers": {}, "completed": False}
        ctx = setup.SetupContext(
            state=state,
            state_path=self.state_path,
            config_path=self.config_path,
            input_fn=lambda _p: "",
        )
        buf = io.StringIO()
        with mock.patch.object(system, "pick_port", return_value=system.PortChoice(8792, True, "vm-mcp (pid 42)", False)), \
             mock.patch.object(setup, "_setup_tailscale", return_value="https://box.tail.ts.net") as ts_mock, \
             redirect_stdout(buf):
            setup.run_access_url(ctx)

        self.assertIn("Port 8791 is in use by vm-mcp (pid 42); using 8792 instead.", buf.getvalue())
        self.assertIn("Recommended: full access", buf.getvalue())
        ts_mock.assert_called_once_with(ctx, 8792)
        self.assertEqual(ctx.answers["port"], 8792)
        self.assertEqual(ctx.answers["access_mode"], "full")
        self.assertEqual(ctx.answers["tunnel_type"], "tailscale")
        self.assertEqual(ctx.answers["public_url"], "https://box.tail.ts.net")

    def test_tailscale_batch_sudo_and_funnel_reuse(self):
        state = {"version": 1, "done": [], "answers": {"port": 8791}, "completed": False}
        prompts: list[str] = []
        ctx = setup.SetupContext(
            state=state,
            state_path=self.state_path,
            config_path=self.config_path,
            input_fn=lambda p: (prompts.append(p), "")[1],
        )
        serve_json = json.dumps({
            "TCP": {"443": {"HTTPS": True}},
            "Web": {"box.tail.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8791"}}}},
            "AllowFunnel": {"box.tail.ts.net:443": True},
        })
        sudo_cmds = []
        with mock.patch.object(system, "current_user", return_value="alice"), \
             mock.patch("shutil.which", side_effect=lambda x: "/usr/bin/tailscale" if x == "tailscale" else "/usr/bin/systemctl"), \
             mock.patch.object(setup, "_tailscaled_active", return_value=False), \
             mock.patch.object(setup, "_tailscale_operator", return_value=""), \
             mock.patch.object(system, "run_sudo", side_effect=lambda cmd, **kw: (sudo_cmds.append(cmd), 0)[1]), \
             mock.patch.object(setup, "_tailscale_raw_status", return_value=("Running", "box.tail.ts.net")), \
             mock.patch.object(system, "tailscale_serve_status", return_value=serve_json), \
             redirect_stdout(io.StringIO()):
            url = setup._setup_tailscale(ctx, 8791)

        self.assertEqual(url, "https://box.tail.ts.net")
        self.assertEqual(ctx.answers["funnel_https_port"], 443)
        self.assertEqual(len(prompts), 1)
        self.assertIn("start tailscaled", prompts[0])
        self.assertIn("let alice manage Tailscale without sudo", prompts[0])
        self.assertEqual(sudo_cmds, [
            ["systemctl", "enable", "--now", "tailscaled"],
            ["/usr/bin/tailscale", "set", "--operator=alice"],
        ])

    def test_sign_in_detects_account_and_probes_once(self):
        state = {"version": 1, "done": [], "answers": {}, "completed": False}
        fake_bridge = types.ModuleType("agy_at_home.bridge")
        fake_bridge.ensure_browser = mock.Mock()
        fake_bridge.detect_signed_in_account = mock.Mock(return_value="alice@gmail.com")
        fake_bridge.probe_account = mock.Mock(return_value={
            "account": "alice@gmail.com",
            "modes": {"auto": True, "fast": True, "deep": True, "code": True},
            "task_mode": True,
            "connector": False,
            "url_prefix": "https://gemini.google.com/u/0",
        })
        ctx = setup.SetupContext(
            state=state,
            state_path=self.state_path,
            config_path=self.config_path,
            input_fn=lambda _p: "",   # press Enter to accept detected account
        )
        with mock.patch.dict("sys.modules", {"agy_at_home.bridge": fake_bridge}), \
             mock.patch.object(agy_at_home, "bridge", fake_bridge, create=True), \
             mock.patch.object(setup, "_is_headless", return_value=False), \
             mock.patch.object(setup, "_open_url_in_bridge_browser", return_value=True), \
             redirect_stdout(io.StringIO()):
            setup.run_sign_in(ctx)

        fake_bridge.detect_signed_in_account.assert_called_once()
        fake_bridge.probe_account.assert_called_once_with("alice@gmail.com", "AGY at Home")
        self.assertEqual(ctx.answers["account"], "alice@gmail.com")
        self.assertEqual(config.read_env_file(self.config_path).get("AGY_AT_HOME_ACCOUNT"), "alice@gmail.com")

    def test_plan_check_saves_auto_when_deep_unavailable(self):
        state = {
            "version": 1,
            "done": [],
            "answers": {
                "account": "user@example.com",
                "probe": {
                    "account": "user@example.com",
                    "modes": {"auto": True, "fast": False, "deep": False, "code": False},
                    "task_mode": False,
                    "connector": False,
                    "url_prefix": "https://gemini.google.com/u/0",
                },
            },
            "completed": False,
        }
        ctx = setup.SetupContext(state=state, state_path=self.state_path, config_path=self.config_path,
                                 ran_steps={"sign_in"})
        buf = io.StringIO()
        with redirect_stdout(buf):
            setup.run_plan(ctx)
        self.assertEqual(ctx.answers["model"], "auto")
        saved = config.read_env_file(self.config_path)
        self.assertEqual(saved.get("AGY_AT_HOME_MODEL"), "auto")
        self.assertIn("-m auto", buf.getvalue())

    def test_plan_check_saves_deep_when_deep_available(self):
        state = {
            "version": 1,
            "done": [],
            "answers": {
                "account": "pro@example.com",
                "probe": {
                    "account": "pro@example.com",
                    "modes": {"auto": True, "fast": True, "deep": True, "code": True},
                    "task_mode": True,
                    "connector": True,
                    "url_prefix": "https://gemini.google.com/u/0",
                },
            },
            "completed": False,
        }
        ctx = setup.SetupContext(state=state, state_path=self.state_path, config_path=self.config_path,
                                 ran_steps={"sign_in"})
        with redirect_stdout(io.StringIO()):
            setup.run_plan(ctx)
        self.assertEqual(ctx.answers["model"], "deep")
        saved = config.read_env_file(self.config_path)
        self.assertEqual(saved.get("AGY_AT_HOME_MODEL"), "deep")

    def test_renewed_token_for_an_existing_client_is_not_a_new_connection(self):
        oauth_file = self.state_dir / "oauth.json"
        oauth_file.write_text(json.dumps({"refresh": {"r0": {"client_id": "claude"}}}))
        _, before = setup._read_oauth_ids(oauth_file)
        oauth_file.write_text(json.dumps({"refresh": {"r9": {"client_id": "claude"}}}))
        tokens, after = setup._read_oauth_ids(oauth_file)
        self.assertEqual(tokens, {"r9"})
        self.assertFalse(after - before)
        oauth_file.write_text(json.dumps({"refresh": {"r9": {"client_id": "claude"}, "r1": {"client_id": "gemini"}}}))
        _, after = setup._read_oauth_ids(oauth_file)
        self.assertEqual(after - before, {"gemini"})

    def test_connector_confirmation_fires_on_new_refresh_token(self):
        (self.state_dir / "passphrase").write_text("secret-pass-42\n")
        oauth_file = self.state_dir / "oauth.json"
        oauth_file.write_text(json.dumps({"clients": {}, "access": {}, "refresh": {}}))

        state = {
            "version": 1,
            "done": [],
            "answers": {
                "account": "user@example.com",
                "public_url": "https://devbox.tail12345.ts.net",
                "connector": "AGY at Home",
                "probe": {"url_prefix": "https://gemini.google.com/u/1"},
            },
            "completed": False,
        }

        events: list[str] = []
        fake_bridge = types.ModuleType("agy_at_home.bridge")

        def fake_probe(acct, conn):
            events.append("probe")
            return {
                "account": "user@example.com",
                "modes": {"auto": True, "fast": True, "deep": True, "code": True},
                "task_mode": True,
                "connector": True,
                "url_prefix": "https://gemini.google.com/u/1",
            }

        fake_bridge.probe_account = mock.Mock(side_effect=fake_probe)

        def write_token_soon():
            time.sleep(0.08)
            oauth_file.write_text(json.dumps({
                "clients": {"c1": {"client_id": "c1"}},
                "access": {"a1": {}},
                "refresh": {"r1": {"client_id": "c1"}},
            }))

        t = threading.Thread(target=write_token_soon, daemon=True)
        t.start()

        def fake_input(prompt: str) -> str:
            events.append(f"input:{prompt[:20]}")
            return ""

        ctx = setup.SetupContext(
            state=state,
            state_path=self.state_path,
            config_path=self.config_path,
            poll_interval=0.02,
            input_fn=fake_input,
        )
        buf = io.StringIO()
        with mock.patch.dict("sys.modules", {"agy_at_home.bridge": fake_bridge}), \
             mock.patch.object(agy_at_home, "bridge", fake_bridge, create=True), \
             mock.patch.object(config, "server_state_dir", return_value=self.state_dir), \
             mock.patch.object(setup, "_open_url_in_bridge_browser", return_value=True) as open_mock, \
             mock.patch.object(setup, "_copy_to_clipboard", return_value=True) as clip_mock, \
             redirect_stdout(buf):
            setup.run_connector(ctx)
        t.join(timeout=2)

        output = buf.getvalue()
        open_mock.assert_called_once_with("https://gemini.google.com/u/1/customize/connectors")
        clip_mock.assert_called_once_with("https://devbox.tail12345.ts.net/mcp")
        self.assertIn("copied to the clipboard", output)
        self.assertIn("https://devbox.tail12345.ts.net/mcp", output)
        self.assertIn("secret-pass-42", output)
        self.assertIn("Gemini authorized your server", output)
        self.assertIn('"AGY at Home" is connected in Gemini', output)
        fake_bridge.probe_account.assert_called_once_with("user@example.com", "AGY at Home")
        # Must wait for Enter after step 6 BEFORE calling probe_account
        self.assertLess(events.index("input:Finish step 6 (name "), events.index("probe"))

    def test_connector_existing_oauth_not_in_gemini_continues_full_flow(self):
        (self.state_dir / "passphrase").write_text("secret-pass\n")
        oauth_file = self.state_dir / "oauth.json"
        oauth_file.write_text(json.dumps({"clients": {"c1": {}}, "access": {}, "refresh": {"r1": {"client_id": "c1"}}}))

        state = {
            "version": 1,
            "done": [],
            "answers": {
                "account": "user@example.com",
                "public_url": "https://devbox.tail12345.ts.net",
                "connector": "AGY at Home",
                "probe": {"url_prefix": "https://gemini.google.com/u/0"},
            },
            "completed": False,
        }

        fake_bridge = types.ModuleType("agy_at_home.bridge")
        fake_bridge.probe_account = mock.Mock(side_effect=[
            {"account": "user@example.com", "connector": False, "url_prefix": "https://gemini.google.com/u/0"},
            {"account": "user@example.com", "connector": False, "url_prefix": "https://gemini.google.com/u/0"},
            {"account": "user@example.com", "connector": True, "url_prefix": "https://gemini.google.com/u/0"},
        ])

        def write_new_client():
            time.sleep(0.08)
            oauth_file.write_text(json.dumps({
                "clients": {"c1": {}, "c2": {}},
                "access": {},
                "refresh": {"r1": {"client_id": "c1"}, "r2": {"client_id": "c2"}},
            }))

        t = threading.Thread(target=write_new_client, daemon=True)
        t.start()

        # 1: Keep existing? -> y; 2: Finish step 6 Enter -> ""; 3: Custom name -> "My Custom Box"; 4: Permissions Enter -> ""
        answers = iter(["y", "", "My Custom Box", ""])
        ctx = setup.SetupContext(
            state=state,
            state_path=self.state_path,
            config_path=self.config_path,
            poll_interval=0.02,
            input_fn=lambda _prompt: next(answers),
        )
        with mock.patch.dict("sys.modules", {"agy_at_home.bridge": fake_bridge}), \
             mock.patch.object(agy_at_home, "bridge", fake_bridge, create=True), \
             mock.patch.object(config, "server_state_dir", return_value=self.state_dir), \
             mock.patch.object(setup, "_open_url_in_bridge_browser", return_value=True), \
             mock.patch.object(setup, "_copy_to_clipboard", return_value=False), \
             redirect_stdout(io.StringIO()):
            setup.run_connector(ctx)
        t.join(timeout=2)

        self.assertEqual(ctx.answers["connector"], "My Custom Box")
        self.assertEqual(config.read_env_file(self.config_path).get("AGY_AT_HOME_CONNECTOR"), "My Custom Box")

    def test_bridge_detect_signed_in_account_and_empty_string_default(self):
        fake_br = mock.Mock()
        fake_br.eval.return_value = "Google Account: Jane Doe (jane@gmail.com)"
        with mock.patch.object(bridge, "Browser", return_value=fake_br) as br_cls:
            self.assertEqual(bridge.detect_signed_in_account(), "jane@gmail.com")
        br_cls.assert_called_once_with(session="agyh-setup")

        # probe_account("", ...) must not fall back to bridge.ACCOUNT
        fake_br2 = mock.Mock()
        fake_br2.run.side_effect = lambda *a, **kw: "https://gemini.google.com/u/0/app" if a[:2] == ("get", "url") else ""
        fake_br2.try_ref.return_value = None
        fake_br2.eval.return_value = "Google Account: Default (default@gmail.com)"
        with mock.patch.object(bridge, "ACCOUNT", "other@gmail.com"), \
             mock.patch.object(bridge, "ensure_browser"), \
             mock.patch.object(bridge, "Browser", return_value=fake_br2):
            res = bridge.probe_account("", "AGY at Home")
        self.assertEqual(res["account"], "default@gmail.com")
        fake_br2.run.assert_any_call("tab", "new", "https://gemini.google.com/app")

    def test_server_rechecks_port_rewrites_cloudflare_and_enables_linger(self):
        server_dir = self.tmp / "server"
        server_dir.mkdir()
        (server_dir / "install.sh").write_text("#!/bin/sh\nexit 0\n")
        cf_cfg = self.tmp / "agy-at-home.yml"
        cf_cfg.write_text("tunnel: tid\ningress:\n  - hostname: mcp.ex.com\n    service: http://127.0.0.1:8791\n")

        state = {
            "version": 1,
            "done": [],
            "answers": {
                "server_dir": str(server_dir),
                "port": 8791,
                "access_mode": "full",
                "tunnel_type": "cloudflare",
                "tunnel_config": str(cf_cfg),
                "public_url": "https://mcp.ex.com",
            },
            "completed": False,
        }
        ctx = setup.SetupContext(
            state=state,
            state_path=self.state_path,
            config_path=self.config_path,
            poll_interval=0.01,
            health_timeout=2.0,
            input_fn=lambda _p: "",
        )
        run_envs = []

        def fake_subproc(cmd, **kw):
            if str(server_dir / "install.sh") in cmd[0]:
                run_envs.append(kw.get("env") or {})
                return mock.Mock(returncode=0, stdout="", stderr="")
            if cmd[0] == "loginctl":
                return mock.Mock(returncode=0, stdout="Linger=no\n", stderr="")
            return mock.Mock(returncode=0, stdout="active\n", stderr="")

        with mock.patch.object(system, "pick_port", return_value=system.PortChoice(8792, True, "vm-mcp (pid 1)", False)), \
             mock.patch.object(system, "current_user", return_value="alice"), \
             mock.patch.object(system, "run_sudo", return_value=0) as sudo_mock, \
             mock.patch("shutil.which", return_value="/usr/bin/loginctl"), \
             mock.patch("subprocess.run", side_effect=fake_subproc), \
             mock.patch.object(setup, "_unit_active", return_value=True), \
             mock.patch.object(setup, "_wait_health", return_value=(True, 200, "ok")), \
             redirect_stdout(io.StringIO()):
            setup.run_server(ctx)

        self.assertIn("service: http://127.0.0.1:8792", cf_cfg.read_text())
        self.assertEqual(run_envs[0].get("PORT"), "8792")
        self.assertEqual(run_envs[0].get("AGY_AT_HOME_SETUP"), "1")
        sudo_mock.assert_called_once()
        self.assertEqual(sudo_mock.call_args[0][0], ["loginctl", "enable-linger", "alice"])

    def test_live_test_prints_t3_snippet_when_settings_exist(self):
        t3_settings = self.home / ".t3" / "userdata" / "settings.json"
        t3_settings.parent.mkdir(parents=True)
        t3_settings.write_text("{}\n")
        state = {
            "version": 1,
            "done": [],
            "answers": {
                "public_url": "https://box.tail.ts.net",
                "access_mode": "full",
                "account": "alice@gmail.com",
                "model": "deep",
                "connector": "AGY at Home",
            },
            "completed": False,
        }
        ctx = setup.SetupContext(state=state, state_path=self.state_path, config_path=self.config_path)
        buf = io.StringIO()
        with mock.patch.object(setup.doctor, "live_test", return_value=None), \
             redirect_stdout(buf):
            setup.run_live_test(ctx)
        out = buf.getvalue()
        self.assertIn("Setup complete!", out)
        self.assertIn("acpRegistry", out)


if __name__ == "__main__":
    unittest.main()
